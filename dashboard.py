"""Password-protected web dashboard, served from the bot's own process."""
import asyncio, hmac, pathlib, re, secrets
import discord
from aiohttp import web
import settings

PAGE = pathlib.Path(__file__).with_name("dashboard.html")
LOGIN = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in</title><style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0f1117;color:#e6e8ee;
font:15px system-ui,sans-serif}form{background:#171a23;border:1px solid #262a36;border-radius:14px;padding:28px;width:min(320px,85vw)}
input,button{box-sizing:border-box;width:100%;padding:11px;border-radius:8px;border:1px solid #333848;background:#0f1117;color:inherit;font:inherit}
button{margin-top:12px;background:#5865f2;border:0;cursor:pointer}p{color:#ed4245}</style>
<form method="post" action="/login"><h2>Bot dashboard</h2>{error}
<input type="password" name="password" placeholder="Password" required autofocus><button>Sign in</button></form>"""

class Invalid(Exception):
    pass

def need(condition, message):
    if not condition:
        raise Invalid(message)

def authed(request):
    return request.cookies.get("session") in request.app["sessions"]

def find_guild(app):
    bot, config = app["bot"], app["data"]["config"]
    for guild in bot.guilds:
        if any(guild.get_channel(v) or guild.get_role(v) for v in config.values()):
            return guild
    return bot.guilds[0] if bot.guilds else None

def choices(guild, kind):
    if kind == "role":
        return [r for r in reversed(guild.roles) if not r.is_default() and not r.managed]
    return guild.text_channels if kind == "text" else guild.categories

@web.middleware
async def guard(request, handler):
    if request.path != "/login" and not authed(request):
        if request.path.startswith("/api/"):
            return web.json_response({"error": "Please sign in again."}, status=401)
        raise web.HTTPFound("/login")
    # A JSON content type cannot be sent cross-site without permission, which blocks forged requests.
    if request.path.startswith("/api/") and request.method == "POST" and request.content_type != "application/json":
        return web.json_response({"error": "Expected JSON."}, status=415)
    try:
        response = await handler(request)
    except Invalid as error:
        return web.json_response({"error": str(error)}, status=400)
    except discord.HTTPException as error:
        return web.json_response({"error": f"Discord refused: {error.text}"}, status=502)
    response.headers["Cache-Control"] = "no-store"
    return response

async def login_page(request):
    return web.Response(text=LOGIN.replace("{error}", ""), content_type="text/html")

async def login(request):
    given = str((await request.post()).get("password", ""))
    async with request.app["login_lock"]:  # one guess at a time, slowed after a miss
        if not hmac.compare_digest(given.encode(), request.app["password"].encode()):
            await asyncio.sleep(1)
            return web.Response(text=LOGIN.replace("{error}", "<p>Wrong password.</p>"), content_type="text/html", status=401)
    token = secrets.token_urlsafe(32)
    request.app["sessions"].add(token)
    response = web.HTTPFound("/")
    response.set_cookie("session", token, httponly=True, samesite="Strict", max_age=7 * 86400,
                        secure=request.headers.get("X-Forwarded-Proto") == "https")
    return response

async def logout(request):
    request.app["sessions"].discard(request.cookies.get("session"))
    return web.json_response({})

async def index(request):
    return web.FileResponse(PAGE)

async def state(request):
    app = request.app
    data, guild = app["data"], find_guild(app)
    if not guild:
        return web.json_response({"ready": False})

    def name(user_id):
        member = guild.get_member(int(user_id))
        return member.display_name if member else f"User {user_id}"

    staff = set(data["totals"]) | set(data["shifts"])
    return web.json_response({
        "ready": True,
        "guild": {"name": guild.name, "members": guild.member_count},
        "server": [{"key": key, "label": label, "value": str(data["config"].get(key) or ""),
                    "options": [{"id": str(x.id), "name": x.name} for x in choices(guild, kind)]}
                   for key, (label, kind) in settings.SERVER.items()],
        "texts": [{"key": key, "group": group, "label": label, "max": limit, "default": default,
                   "value": data.get("text", {}).get(key) or default}
                  for key, (group, label, default, limit) in settings.TEXTS.items()],
        "questions": data.get("questions") or settings.QUESTIONS,
        "colors": [{"key": key, "label": label,
                    "value": data.get("colors", {}).get(key) or (key == "default" and data.get("color")) or default}
                   for key, (label, default) in settings.COLORS.items()],
        "types": data.get("infraction_types") or settings.INFRACTION_TYPES,
        "maxQuestions": settings.MAX_QUESTIONS,
        "status": data.get("status", ""),
        "disabled": data.get("disabled", []),
        "commands": [{"name": c.name, "description": c.description}
                     for c in app["bot"].tree.get_commands() if c.name != "setup"],
        "infractions": [{"id": x["id"], "member": name(x["user"]), "type": x["type"], "reason": x["reason"],
                         "by": name(x["by"])} for x in reversed(data["infractions"])],
        "shifts": sorted(({"member": name(u), "minutes": data["totals"].get(u, 0), "active": u in data["shifts"]}
                          for u in staff), key=lambda row: -row["minutes"]),
    })

async def save(request):
    app = request.app
    data, guild, body = app["data"], find_guild(app), await request.json()
    need(guild, "The bot isn't in a server yet.")
    # Validate everything before changing anything.
    try:
        config = {}
        for key, (label, kind) in settings.SERVER.items():
            value = body["config"].get(key)
            if value:
                need(int(value) in {x.id for x in choices(guild, kind)}, f"{label}: pick one from the list.")
                config[key] = int(value)
        texts = {}
        for key, (group, label, default, limit) in settings.TEXTS.items():
            value = str(body["texts"].get(key, "")).replace("\r\n", "\n").strip()
            need(len(value) <= limit, f"{group}, {label}: {limit} characters at most.")
            if value and value != default:
                texts[key] = value
        questions = [{"label": str(q["label"]).strip(), "long": bool(q["long"])} for q in body["questions"]]
        need(1 <= len(questions) <= settings.MAX_QUESTIONS,
             f"The application form needs 1 to {settings.MAX_QUESTIONS} questions.")
        need(all(1 <= len(q["label"]) <= 45 for q in questions), "Each question needs 1 to 45 characters.")
        colors = {key: str(body["colors"][key]) for key in settings.COLORS}
        need(all(re.fullmatch("#[0-9a-fA-F]{6}", c) for c in colors.values()), "Colors must look like #2B6CB0.")
        types = [str(t).strip() for t in body["types"]]
        need(1 <= len(types) <= 25 and all(1 <= len(t) <= 50 for t in types) and len(set(types)) == len(types),
             "Use 1 to 25 different infraction types, each up to 50 characters.")
        status = str(body["status"]).strip()
        need(len(status) <= 128, "Bot status: 128 characters at most.")
        names = {c.name for c in app["bot"].tree.get_commands()} - {"setup"}
        disabled = sorted(names & set(body["disabled"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        raise Invalid("That request was incomplete. Reload the page and try again.")
    data.update(config=config, text=texts, questions=questions, colors=colors, infraction_types=types,
                status=status, disabled=disabled)
    app["save"]()
    await app["apply_status"]()
    return web.json_response({})

async def panel(request):
    guild, body = find_guild(request.app), await request.json()
    need(guild, "The bot isn't in a server yet.")
    need(body.get("kind") in ("ticket", "apply"), "Unknown panel.")
    channel = next((c for c in guild.text_channels if str(c.id) == body.get("channel")), None)
    need(channel, "Pick a channel first.")
    await request.app["send_panel"](channel, body["kind"])
    return web.json_response({})

async def delete_infraction(request):
    data, number = request.app["data"], (await request.json()).get("id")
    data["infractions"] = [x for x in data["infractions"] if x["id"] != number]
    request.app["save"]()
    return web.json_response({})

def create_app(bot, data, save_data, send_panel, apply_status, password):
    app = web.Application(middlewares=[guard])
    app.update(bot=bot, data=data, save=save_data, send_panel=send_panel, apply_status=apply_status,
               password=password, sessions=set(), login_lock=asyncio.Lock())
    app.add_routes([web.get("/", index), web.get("/login", login_page), web.post("/login", login),
                    web.get("/api/state", state), web.post("/api/save", save), web.post("/api/panel", panel),
                    web.post("/api/logout", logout), web.post("/api/infractions/delete", delete_infraction)])
    return app

async def start(app, port):
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
