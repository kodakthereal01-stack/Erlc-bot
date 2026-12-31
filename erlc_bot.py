"""ERLC Discord-bot.  Kræver: pip install "discord.py>=2.6" python-dotenv aiohttp"""
import json, os, time, datetime as dt
import aiohttp, discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.environ["DISCORD_TOKEN"]
ERLC_KEY = os.getenv("ERLC_SERVER_KEY")
ERLC_API = "https://api.erlc.gg/v2/server"
DATA_FILE = "data.json"
NO_PING = discord.AllowedMentions.none()

try:
    with open(DATA_FILE, encoding="utf-8") as f:
        DATA = json.load(f)
except FileNotFoundError:
    DATA = {"config": {}, "infractions": [], "shifts": {}, "totals": {}, "next_id": 1}

def save():
    with open(DATA_FILE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(DATA, f, indent=2, ensure_ascii=False)
    os.replace(DATA_FILE + ".tmp", DATA_FILE)

def cfg(key):
    return DATA["config"].get(key)

def is_staff(m: discord.Member):
    return m.guild_permissions.administrator or any(r.id == cfg("staff_role") for r in m.roles)

def is_hr(m: discord.Member):
    return m.guild_permissions.administrator or any(r.id == cfg("hr_role") for r in m.roles)

def check(func):
    async def predicate(i: discord.Interaction):
        return func(i.user)
    return app_commands.check(predicate)

staff_only, hr_only = check(is_staff), check(is_hr)
admin_only = check(lambda m: m.guild_permissions.administrator)

def outranks(actor: discord.Member, target: discord.Member):
    return actor.id == actor.guild.owner_id or (target.id != actor.guild.owner_id and actor.top_role > target.top_role)

def embed(title, text="", color=0x2B6CB0):
    return discord.Embed(title=title, description=text, color=color, timestamp=discord.utils.utcnow())

async def post(guild, key, **kwargs):
    ch = guild.get_channel(cfg(key) or 0)
    if ch:
        await ch.send(**kwargs)
    return ch

async def reply(i, text):
    await i.response.send_message(text, ephemeral=True)

# ---------- Tickets ----------
class CloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Luk ticket", style=discord.ButtonStyle.danger, custom_id="ticket:close")
    async def close(self, i: discord.Interaction, _):
        if not (is_staff(i.user) or i.channel.topic == str(i.user.id)):
            return await reply(i, "Du kan ikke lukke denne ticket.")
        await i.response.defer()
        lines = [f"[{m.created_at:%d-%m %H:%M}] {m.author}: {m.content}"
                 async for m in i.channel.history(limit=None, oldest_first=True)]
        path = f"{i.channel.name}.txt"
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        await post(i.guild, "log_channel", content=f"Ticket lukket af {i.user}", file=discord.File(path))
        os.remove(path)
        await i.channel.delete()

class TicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Åbn ticket", emoji="🎫", custom_id="ticket:open")
    async def open(self, i: discord.Interaction, _):
        g = i.guild
        if any(c.topic == str(i.user.id) for c in g.text_channels):
            return await reply(i, "Du har allerede en åben ticket.")
        await i.response.defer(ephemeral=True)
        ow = {g.default_role: discord.PermissionOverwrite(view_channel=False),
              i.user: discord.PermissionOverwrite(view_channel=True, send_messages=True),
              g.me: discord.PermissionOverwrite(view_channel=True, send_messages=True)}
        role = g.get_role(cfg("staff_role") or 0)
        if role:
            ow[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
        ch = await g.create_text_channel(f"ticket-{i.user.name}", overwrites=ow,
                                         category=g.get_channel(cfg("ticket_category") or 0),
                                         topic=str(i.user.id))
        await ch.send(f"{i.user.mention} beskriv dit problem, så hjælper staff dig.", view=CloseView())
        await i.followup.send(f"Din ticket: {ch.mention}", ephemeral=True)

# ---------- Ansøgninger ----------
class ApplyModal(discord.ui.Modal, title="Staff-ansøgning"):
    age = discord.ui.TextInput(label="Hvor gammel er du?", max_length=20)
    roblox = discord.ui.TextInput(label="Roblox-brugernavn", max_length=40)
    exp = discord.ui.TextInput(label="Din erfaring", style=discord.TextStyle.paragraph, max_length=900)
    why = discord.ui.TextInput(label="Hvorfor vil du være staff?", style=discord.TextStyle.paragraph, max_length=900)
    case = discord.ui.TextInput(label="En spiller laver RDM. Hvad gør du?", style=discord.TextStyle.paragraph, max_length=900)

    async def on_submit(self, i: discord.Interaction):
        e = embed("Ny ansøgning", f"Fra {i.user.mention}")
        for item in self.children:
            e.add_field(name=item.label, value=item.value, inline=False)
        e.set_footer(text=str(i.user.id))
        ch = await post(i.guild, "application_channel", embed=e, view=ReviewView())
        await reply(i, "Ansøgningen er sendt!" if ch else "Ansøgningskanalen er ikke sat op.")

class ReviewView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def decide(self, i: discord.Interaction, accepted: bool):
        if not is_hr(i.user):
            return await reply(i, "Kun HR kan afgøre ansøgninger.")
        await i.response.defer()
        e = i.message.embeds[0]
        member = i.guild.get_member(int(e.footer.text))
        word = "godkendt ✅" if accepted else "afvist ❌"
        if member:
            role = i.guild.get_role(cfg("staff_role") or 0)
            if accepted and role:
                await member.add_roles(role)
            try:
                await member.send(f"Din ansøgning til {i.guild.name} blev {word}")
            except discord.Forbidden:
                pass
        e.add_field(name="Resultat", value=f"{word} af {i.user.mention}", inline=False)
        await i.message.edit(embed=e, view=None)

    @discord.ui.button(label="Godkend", style=discord.ButtonStyle.success, custom_id="app:yes")
    async def yes(self, i, _):
        await self.decide(i, True)

    @discord.ui.button(label="Afvis", style=discord.ButtonStyle.danger, custom_id="app:no")
    async def no(self, i, _):
        await self.decide(i, False)

class ApplyView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Ansøg", emoji="📝", style=discord.ButtonStyle.primary, custom_id="app:open")
    async def apply(self, i: discord.Interaction, _):
        await i.response.send_modal(ApplyModal())

# ---------- Bot ----------
class Bot(commands.Bot):
    async def setup_hook(self):
        for view in (TicketView(), CloseView(), ApplyView(), ReviewView()):
            self.add_view(view)
        await self.tree.sync()

intents = discord.Intents.default()
intents.members = True
intents.message_content = True  # til ticket-logs
bot = Bot(command_prefix="!", intents=intents)
tree = bot.tree

@bot.event
async def on_member_join(member: discord.Member):
    role = member.guild.get_role(cfg("join_role") or 0)
    if role:
        await member.add_roles(role, reason="Join role")
    e = embed("Velkommen! 👋", f"Velkommen {member.mention} til **{member.guild.name}**!\nDu er medlem nr. {member.guild.member_count}.")
    e.set_thumbnail(url=member.display_avatar.url)
    await post(member.guild, "welcome_channel", content=member.mention, embed=e)

@tree.command(description="Sæt botten op")
@admin_only
async def setup(i: discord.Interaction, staff_rolle: discord.Role, hr_rolle: discord.Role, join_rolle: discord.Role,
                velkomst: discord.TextChannel, log: discord.TextChannel, ansoegninger: discord.TextChannel,
                promotions: discord.TextChannel, infractions: discord.TextChannel, sessions: discord.TextChannel,
                ticket_kategori: discord.CategoryChannel):
    DATA["config"] = dict(staff_role=staff_rolle.id, hr_role=hr_rolle.id, join_role=join_rolle.id,
                          welcome_channel=velkomst.id, log_channel=log.id, application_channel=ansoegninger.id,
                          promo_channel=promotions.id, infract_channel=infractions.id,
                          session_channel=sessions.id, ticket_category=ticket_kategori.id)
    save()
    await reply(i, "Opsætningen er gemt ✅")

@tree.command(description="Få botten til at sige noget")
@staff_only
async def say(i: discord.Interaction, besked: str):
    await i.channel.send(besked, allowed_mentions=NO_PING)
    await reply(i, "Sendt.")
    await post(i.guild, "log_channel", content=f"{i.user} brugte /say: {besked[:1800]}", allowed_mentions=NO_PING)

@tree.command(name="embed", description="Send en embed")
@staff_only
async def embed_cmd(i: discord.Interaction, titel: app_commands.Range[str, 1, 256], tekst: str, farve: str = "2B6CB0"):
    try:
        color = discord.Color.from_str("#" + farve.lstrip("#"))
    except ValueError:
        return await reply(i, "Farven skal være hex, fx FF0000.")
    await i.channel.send(embed=embed(titel, tekst.replace("\\n", "\n"), color))
    await reply(i, "Sendt.")

@tree.command(description="Forfrem en staff")
@hr_only
async def promote(i: discord.Interaction, medlem: discord.Member, ny_rolle: discord.Role, grund: str):
    if ny_rolle >= i.user.top_role and i.user.id != i.guild.owner_id:
        return await reply(i, "Du kan kun give roller under din egen.")
    await medlem.add_roles(ny_rolle, reason=grund)
    e = embed("🎉 Forfremmelse", f"{medlem.mention} er forfremmet til {ny_rolle.mention}\n**Grund:** {grund}\n**Af:** {i.user.mention}", 0x38A169)
    await post(i.guild, "promo_channel", content=medlem.mention, embed=e)
    await reply(i, "Forfremmet.")

@tree.command(description="Giv en staff en infraction")
@app_commands.choices(type=[app_commands.Choice(name=n, value=n) for n in ("Advarsel", "Strike", "Degradering", "Suspendering", "Fyring")])
@hr_only
async def infract(i: discord.Interaction, medlem: discord.Member, type: str, grund: str):
    if not outranks(i.user, medlem):
        return await reply(i, "Du kan ikke straffe en med samme eller højere rang.")
    num = DATA["next_id"]
    DATA["next_id"] += 1
    DATA["infractions"].append(dict(id=num, user=medlem.id, type=type, reason=grund, by=i.user.id))
    save()
    e = embed(f"⚠️ Infraction #{num}: {type}", f"**Staff:** {medlem.mention}\n**Grund:** {grund}\n**Af:** {i.user.mention}", 0xDD6B20)
    await post(i.guild, "infract_channel", content=medlem.mention, embed=e)
    await reply(i, "Registreret. Fjern eventuelle roller manuelt.")

@tree.command(description="Se eller slet infractions")
@hr_only
async def infractions(i: discord.Interaction, medlem: discord.Member, slet_id: int | None = None):
    if slet_id is not None:
        DATA["infractions"] = [x for x in DATA["infractions"] if not (x["id"] == slet_id and x["user"] == medlem.id)]
        save()
    text = "\n".join(f"#{x['id']} {x['type']}: {x['reason']}" for x in DATA["infractions"] if x["user"] == medlem.id)
    await reply(i, text[-1900:] or "Ingen infractions.")

async def punish(i, medlem, grund, action):
    if not outranks(i.user, medlem) or not outranks(i.guild.me, medlem):
        return await reply(i, "Rollehierarkiet tillader det ikke.")
    await i.response.defer(ephemeral=True)
    try:
        await medlem.send(f"Du er blevet {action} fra {i.guild.name}. Grund: {grund}")
    except discord.Forbidden:
        pass
    if action == "bannet":
        await medlem.ban(reason=grund)
    else:
        await medlem.kick(reason=grund)
    await post(i.guild, "log_channel", embed=embed(f"Medlem {action}", f"{medlem} af {i.user.mention}\n{grund}", 0xE53E3E))
    await i.followup.send(f"{medlem} er {action}.", ephemeral=True)

@tree.command(description="Ban et medlem")
@app_commands.default_permissions(ban_members=True)
@app_commands.checks.has_permissions(ban_members=True)
async def ban(i: discord.Interaction, medlem: discord.Member, grund: str):
    await punish(i, medlem, grund, "bannet")

@tree.command(description="Fjern (kick) et medlem")
@app_commands.default_permissions(kick_members=True)
@app_commands.checks.has_permissions(kick_members=True)
async def kick(i: discord.Interaction, medlem: discord.Member, grund: str):
    await punish(i, medlem, grund, "kicket")

@tree.command(description="Unban med bruger-ID")
@app_commands.checks.has_permissions(ban_members=True)
async def unban(i: discord.Interaction, bruger_id: str):
    await i.guild.unban(discord.Object(id=int(bruger_id)))
    await reply(i, "Unbannet.")

@tree.command(description="Giv timeout")
@app_commands.checks.has_permissions(moderate_members=True)
async def timeout(i: discord.Interaction, medlem: discord.Member, minutter: app_commands.Range[int, 1, 40320], grund: str):
    if not outranks(i.user, medlem):
        return await reply(i, "Rollehierarkiet tillader det ikke.")
    await medlem.timeout(dt.timedelta(minutes=minutter), reason=grund)
    await reply(i, "Timeout givet.")

@tree.command(description="Slet beskeder")
@app_commands.checks.has_permissions(manage_messages=True)
async def clear(i: discord.Interaction, antal: app_commands.Range[int, 1, 100]):
    await i.response.defer(ephemeral=True)
    deleted = await i.channel.purge(limit=antal)
    await i.followup.send(f"Slettede {len(deleted)} beskeder.", ephemeral=True)

@tree.command(name="ticket-panel", description="Send ticket-panelet")
@admin_only
async def ticket_panel(i: discord.Interaction):
    await i.channel.send(embed=embed("Support", "Tryk på knappen for at åbne en ticket."), view=TicketView())
    await reply(i, "Sendt.")

@tree.command(name="ansoegning-panel", description="Send ansøgningspanelet")
@admin_only
async def apply_panel(i: discord.Interaction):
    await i.channel.send(embed=embed("Bliv staff", "Tryk på knappen for at ansøge."), view=ApplyView())
    await reply(i, "Sendt.")

# ---------- Roller ----------
ACCENT_ADD, ACCENT_REMOVE, ACCENT_CREATE = 0x57F287, 0xED4245, 0x5865F2
EPHEMERAL_REPLY = False  # gælder succes-svar; fejl ses kun af brugeren selv

def container(title, body, color):
    view = discord.ui.LayoutView()
    view.add_item(discord.ui.Container(
        discord.ui.TextDisplay(f"## {title}"),
        discord.ui.Separator(spacing=discord.SeparatorSpacing.small),
        discord.ui.TextDisplay(body),
        accent_color=color))
    return view

async def respond(i, title, body, color, ephemeral=EPHEMERAL_REPLY):
    await i.response.send_message(view=container(title, body, color), ephemeral=ephemeral, allowed_mentions=NO_PING)

async def send_log(guild, title, body, color):
    try:
        await post(guild, "log_channel", view=container(title, body, color), allowed_mentions=NO_PING)
    except discord.HTTPException as error:
        print(repr(error))

def parse_color(text):
    raw = text.strip().lower()
    try:
        if raw.startswith("#"):
            value = int(raw[1:], 16)
        else:
            value = int(raw, 0)
    except ValueError:
        return None
    return value if 0 <= value <= 0xFFFFFF else None

def role_manage_error(i, role):
    if role.managed:
        return "Rollen styres af en integration og kan ikke ændres."
    if role.is_default():
        return "@everyone kan ikke gives eller fjernes."
    if role >= i.guild.me.top_role:
        return "Botten kan ikke håndtere en rolle på højde med eller over sin egen højeste rolle."
    if i.user.id != i.guild.owner_id and role >= i.user.top_role:
        return "Du kan ikke håndtere en rolle på højde med eller over din egen højeste rolle."
    return None

role_group = app_commands.Group(name="role", description="Administrer roller", guild_only=True,
                                default_permissions=discord.Permissions(manage_roles=True))

async def change_role(i, user, role, adding):
    failed = "Kunne ikke give rollen" if adding else "Kunne ikke fjerne rollen"
    if not isinstance(user, discord.Member):
        return await respond(i, failed, "Brugeren er ikke på serveren.", ACCENT_REMOVE, True)
    error = role_manage_error(i, role)
    if not error and (user.get_role(role.id) is not None) == adding:
        error = "Medlemmet har allerede rollen." if adding else "Medlemmet har ikke rollen."
    if error:
        return await respond(i, failed, error, ACCENT_REMOVE, True)
    action = user.add_roles if adding else user.remove_roles
    await action(role, reason=f"/role af {i.user}")
    title = "Rolle givet" if adding else "Rolle fjernet"
    color = ACCENT_ADD if adding else ACCENT_REMOVE
    body = f"**Medlem:** {user.mention}\n**Rolle:** {role.mention}\n**Af:** {i.user.mention}"
    await respond(i, title, body, color)
    await send_log(i.guild, title, body, color)

@role_group.command(name="add", description="Giv et medlem en rolle")
@app_commands.checks.has_permissions(manage_roles=True)
async def role_add(i: discord.Interaction, user: discord.Member | discord.User, role: discord.Role):
    await change_role(i, user, role, True)

@role_group.command(name="remove", description="Fjern en rolle fra et medlem")
@app_commands.checks.has_permissions(manage_roles=True)
async def role_remove(i: discord.Interaction, user: discord.Member | discord.User, role: discord.Role):
    await change_role(i, user, role, False)

@role_group.command(name="create", description="Opret en ny rolle")
@app_commands.describe(color="Fx #FF0000 eller 0xFF0000")
@app_commands.checks.has_permissions(manage_roles=True)
async def role_create(i: discord.Interaction, name: app_commands.Range[str, 1, 100], color: str | None = None):
    value = parse_color(color) if color else 0
    if value is None:
        return await respond(i, "Kunne ikke oprette rollen", "Ugyldig farve. Brug fx #FF0000.", ACCENT_REMOVE, True)
    role = await i.guild.create_role(name=name, colour=discord.Colour(value), reason=f"/role af {i.user}")
    body = f"**Rolle:** {role.mention}\n**Af:** {i.user.mention}"
    await respond(i, "Rolle oprettet", body, ACCENT_CREATE)
    await send_log(i.guild, "Rolle oprettet", body, ACCENT_CREATE)

tree.add_command(role_group)

# ---------- ERLC ----------
@tree.command(description="Session-besked")
@app_commands.choices(status=[app_commands.Choice(name=n, value=n) for n in ("afstemning", "start", "slut")])
@staff_only
async def session(i: discord.Interaction, status: str):
    titles = {"afstemning": ("🗳️ Session-afstemning", "Reagér med ✅ hvis du vil joine."),
              "start": ("🟢 Sessionen er startet", "Join serveren nu!"),
              "slut": ("🔴 Sessionen er slut", "Tak for i dag!")}
    ch = i.guild.get_channel(cfg("session_channel") or 0)
    if not ch:
        return await reply(i, "Kør /setup først.")
    msg = await ch.send(embed=embed(*titles[status]))
    if status == "afstemning":
        await msg.add_reaction("✅")
    await reply(i, "Sendt.")

@tree.command(description="Start eller stop din vagt")
@staff_only
async def vagt(i: discord.Interaction):
    uid = str(i.user.id)
    start = DATA["shifts"].pop(uid, None)
    if start is None:
        DATA["shifts"][uid] = time.time()
        text = "🟢 Vagt startet."
    else:
        mins = int((time.time() - start) / 60)
        DATA["totals"][uid] = DATA["totals"].get(uid, 0) + mins
        text = f"🔴 Vagt slut: {mins} min. I alt: {DATA['totals'][uid]} min."
    save()
    await reply(i, text)
    await post(i.guild, "log_channel", content=f"{i.user}: {text}")

@tree.command(description="Ansøg om orlov (LOA)")
@staff_only
async def loa(i: discord.Interaction, dage: app_commands.Range[int, 1, 90], grund: str):
    await post(i.guild, "log_channel", embed=embed("📅 LOA-anmodning", f"{i.user.mention}: {dage} dage\n{grund}"))
    await reply(i, "Sendt til ledelsen.")

async def erlc(method, url, **kwargs):
    if not ERLC_KEY:
        return 0, {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
        async with s.request(method, url, headers={"server-key": ERLC_KEY}, **kwargs) as r:
            return r.status, await r.json(content_type=None)

@tree.command(name="erlc-status", description="Se status på ERLC-serveren")
async def erlc_status(i: discord.Interaction):
    await i.response.defer()
    status, d = await erlc("GET", ERLC_API + "?Players=true")
    if status != 200:
        return await i.followup.send(f"Kunne ikke hente data (fejl {status}).")
    names = "\n".join(f"{p['Player'].split(':')[0]} ({p['Team']})" for p in d.get("Players", []))
    e = embed(d["Name"], names[:4000] or "Ingen spillere online.")
    e.add_field(name="Spillere", value=f"{d['CurrentPlayers']}/{d['MaxPlayers']}")
    e.add_field(name="Join-kode", value=d.get("JoinKey", "?"))
    await i.followup.send(embed=e)

@tree.command(name="erlc-kommando", description="Kør en kommando i spillet, fx :h Hej")
@admin_only
async def erlc_command(i: discord.Interaction, kommando: str):
    await i.response.defer(ephemeral=True)
    status, _ = await erlc("POST", ERLC_API + "/command", json={"command": kommando})
    await i.followup.send("Udført ✅" if status == 200 else f"Fejl {status}.", ephemeral=True)
    await post(i.guild, "log_channel", content=f"{i.user} kørte `{kommando[:200]}` (status {status})")

@tree.error
async def on_error(i: discord.Interaction, error):
    if isinstance(error, app_commands.CheckFailure):
        text = "Du har ikke adgang til den kommando."
    else:
        print(repr(error))
        text = "Noget gik galt. Tjek botens rettigheder og konsollen."
    if i.response.is_done():
        await i.followup.send(text, ephemeral=True)
    else:
        await reply(i, text)

bot.run(TOKEN)
