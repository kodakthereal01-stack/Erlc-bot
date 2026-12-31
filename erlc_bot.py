"""ERLC Discord bot.  Requires: pip install "discord.py>=2.6" python-dotenv aiohttp"""
import json, os, time, datetime as dt
import aiohttp, discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
import dashboard, settings

load_dotenv()
TOKEN = os.environ["DISCORD_TOKEN"]
ERLC_KEY = os.getenv("ERLC_SERVER_KEY")
ERLC_API = "https://api.erlc.gg/v2/server"
# On Railway, a volume keeps settings across deploys.
DATA_FILE = os.path.join(os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "."), "data.json")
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

def txt(key, **values):
    value = DATA.get("text", {}).get(key) or settings.TEXTS[key][2]
    for name, replacement in values.items():
        value = value.replace("{" + name + "}", str(replacement))
    return value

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

def embed(title, body="", color=None):
    if color is None:
        color = int(DATA.get("color", settings.COLOR)[1:], 16)
    return discord.Embed(title=title, description=body, color=color, timestamp=discord.utils.utcnow())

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

    @discord.ui.button(label="Close ticket", style=discord.ButtonStyle.danger, custom_id="ticket:close")
    async def close(self, i: discord.Interaction, _):
        if not (is_staff(i.user) or i.channel.topic == str(i.user.id)):
            return await reply(i, "You can't close this ticket.")
        await i.response.defer()
        lines = [f"[{m.created_at:%d-%m %H:%M}] {m.author}: {m.content}"
                 async for m in i.channel.history(limit=None, oldest_first=True)]
        path = f"{i.channel.name}.txt"
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        await post(i.guild, "log_channel", content=f"Ticket closed by {i.user}", file=discord.File(path))
        os.remove(path)
        await i.channel.delete()

class TicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.children[0].label = txt("ticket_button")

    @discord.ui.button(label="Open ticket", emoji="🎫", custom_id="ticket:open")
    async def open(self, i: discord.Interaction, _):
        g = i.guild
        if any(c.topic == str(i.user.id) for c in g.text_channels):
            return await reply(i, "You already have an open ticket.")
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
        await ch.send(txt("ticket_open", member=i.user.mention), view=CloseView())
        await i.followup.send(f"Your ticket: {ch.mention}", ephemeral=True)

# ---------- Applications ----------
class ApplyModal(discord.ui.Modal):
    def __init__(self):
        super().__init__(title=txt("apply_form"))
        for q in DATA.get("questions") or settings.QUESTIONS:
            self.add_item(discord.ui.TextInput(
                label=q["label"], max_length=900 if q["long"] else 100,
                style=discord.TextStyle.paragraph if q["long"] else discord.TextStyle.short))

    async def on_submit(self, i: discord.Interaction):
        e = embed("New application", f"From {i.user.mention}")
        for item in self.children:
            e.add_field(name=item.label, value=item.value, inline=False)
        e.set_footer(text=str(i.user.id))
        ch = await post(i.guild, "application_channel", embed=e, view=ReviewView())
        await reply(i, "Your application has been sent!" if ch else "The application channel isn't set up.")

class ReviewView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def decide(self, i: discord.Interaction, accepted: bool):
        if not is_hr(i.user):
            return await reply(i, "Only HR can decide on applications.")
        await i.response.defer()
        e = i.message.embeds[0]
        member = i.guild.get_member(int(e.footer.text))
        word = "accepted ✅" if accepted else "denied ❌"
        if member:
            role = i.guild.get_role(cfg("staff_role") or 0)
            if accepted and role:
                await member.add_roles(role)
            try:
                await member.send(f"Your application to {i.guild.name} was {word}")
            except discord.Forbidden:
                pass
        e.add_field(name="Result", value=f"{word} by {i.user.mention}", inline=False)
        await i.message.edit(embed=e, view=None)

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success, custom_id="app:yes")
    async def yes(self, i, _):
        await self.decide(i, True)

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger, custom_id="app:no")
    async def no(self, i, _):
        await self.decide(i, False)

class ApplyView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.children[0].label = txt("apply_button")

    @discord.ui.button(label="Apply", emoji="📝", style=discord.ButtonStyle.primary, custom_id="app:open")
    async def apply(self, i: discord.Interaction, _):
        await i.response.send_modal(ApplyModal())

# ---------- Panels ----------
async def send_panel(channel, kind):
    if kind == "ticket":
        await channel.send(embed=embed(txt("ticket_title"), txt("ticket_text")), view=TicketView())
    else:
        await channel.send(embed=embed(txt("apply_title"), txt("apply_text")), view=ApplyView())

async def apply_status():
    status = DATA.get("status")
    await bot.change_presence(activity=discord.CustomActivity(name=status) if status else None)

# ---------- Bot ----------
def is_disabled(i):
    return (i.data or {}).get("name") in DATA.get("disabled", [])

class Tree(app_commands.CommandTree):
    async def interaction_check(self, i: discord.Interaction):
        return not is_disabled(i)

class Bot(commands.Bot):
    async def setup_hook(self):
        for view in (TicketView(), CloseView(), ApplyView(), ReviewView()):
            self.add_view(view)
        # Commands are registered per server so changes show at once; drop global copies to avoid duplicates.
        await self.http.bulk_upsert_global_commands(self.application_id, [])
        self.synced = False
        password = os.getenv("DASHBOARD_PASSWORD")
        if password:
            port = int(os.getenv("PORT", "8080"))
            await dashboard.start(dashboard.create_app(self, DATA, save, send_panel, apply_status, password), port)
            print(f"Dashboard listening on port {port}")
        else:
            print("Dashboard is off: set DASHBOARD_PASSWORD to turn it on.")

    async def sync_guild(self, guild):
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    async def on_ready(self):
        if not self.synced:
            for guild in self.guilds:
                await self.sync_guild(guild)
            self.synced = True
        await apply_status()

    async def on_guild_join(self, guild):
        await self.sync_guild(guild)

intents = discord.Intents.default()
intents.members = True
intents.message_content = True  # for ticket logs
bot = Bot(command_prefix="!", intents=intents, tree_cls=Tree)
tree = bot.tree

@bot.event
async def on_member_join(member: discord.Member):
    role = member.guild.get_role(cfg("join_role") or 0)
    if role:
        await member.add_roles(role, reason="Join role")
    values = dict(member=member.mention, server=member.guild.name, count=member.guild.member_count)
    e = embed(txt("welcome_title", **values), txt("welcome_text", **values))
    e.set_thumbnail(url=member.display_avatar.url)
    await post(member.guild, "welcome_channel", content=member.mention, embed=e)

@tree.command(description="Set up the bot")
@admin_only
async def setup(i: discord.Interaction, staff_role: discord.Role, hr_role: discord.Role, join_role: discord.Role,
                welcome: discord.TextChannel, log: discord.TextChannel, applications: discord.TextChannel,
                promotions: discord.TextChannel, infractions: discord.TextChannel, sessions: discord.TextChannel,
                ticket_category: discord.CategoryChannel):
    DATA["config"] = dict(staff_role=staff_role.id, hr_role=hr_role.id, join_role=join_role.id,
                          welcome_channel=welcome.id, log_channel=log.id, application_channel=applications.id,
                          promo_channel=promotions.id, infract_channel=infractions.id,
                          session_channel=sessions.id, ticket_category=ticket_category.id)
    save()
    await reply(i, "Setup saved ✅")

@tree.command(description="Make the bot say something")
@staff_only
async def say(i: discord.Interaction, message: str):
    await i.channel.send(message, allowed_mentions=NO_PING)
    await reply(i, "Sent.")
    await post(i.guild, "log_channel", content=f"{i.user} used /say: {message[:1800]}", allowed_mentions=NO_PING)

@tree.command(name="embed", description="Send an embed")
@staff_only
async def embed_cmd(i: discord.Interaction, title: app_commands.Range[str, 1, 256], text: str, color: str = ""):
    try:
        accent = discord.Color.from_str("#" + color.lstrip("#")) if color else None
    except ValueError:
        return await reply(i, "The color must be hex, e.g. FF0000.")
    await i.channel.send(embed=embed(title, text.replace("\\n", "\n"), accent))
    await reply(i, "Sent.")

@tree.command(description="Promote a staff member")
@hr_only
async def promote(i: discord.Interaction, member: discord.Member, new_role: discord.Role, reason: str):
    if new_role >= i.user.top_role and i.user.id != i.guild.owner_id:
        return await reply(i, "You can only give roles below your own.")
    await member.add_roles(new_role, reason=reason)
    e = embed("🎉 Promotion", f"{member.mention} has been promoted to {new_role.mention}\n**Reason:** {reason}\n**By:** {i.user.mention}", 0x38A169)
    await post(i.guild, "promo_channel", content=member.mention, embed=e)
    await reply(i, "Promoted.")

@tree.command(description="Give a staff member an infraction")
@app_commands.choices(type=[app_commands.Choice(name=n, value=n) for n in ("Warning", "Strike", "Demotion", "Suspension", "Termination")])
@hr_only
async def infract(i: discord.Interaction, member: discord.Member, type: str, reason: str):
    if not outranks(i.user, member):
        return await reply(i, "You can't punish someone of the same or higher rank.")
    num = DATA["next_id"]
    DATA["next_id"] += 1
    DATA["infractions"].append(dict(id=num, user=member.id, type=type, reason=reason, by=i.user.id))
    save()
    e = embed(f"⚠️ Infraction #{num}: {type}", f"**Staff:** {member.mention}\n**Reason:** {reason}\n**By:** {i.user.mention}", 0xDD6B20)
    await post(i.guild, "infract_channel", content=member.mention, embed=e)
    await reply(i, "Recorded. Remove any roles manually.")

@tree.command(description="View or delete infractions")
@hr_only
async def infractions(i: discord.Interaction, member: discord.Member, delete_id: int | None = None):
    if delete_id is not None:
        DATA["infractions"] = [x for x in DATA["infractions"] if not (x["id"] == delete_id and x["user"] == member.id)]
        save()
    text = "\n".join(f"#{x['id']} {x['type']}: {x['reason']}" for x in DATA["infractions"] if x["user"] == member.id)
    await reply(i, text[-1900:] or "No infractions.")

async def punish(i, member, reason, action):
    if not outranks(i.user, member) or not outranks(i.guild.me, member):
        return await reply(i, "The role hierarchy doesn't allow that.")
    await i.response.defer(ephemeral=True)
    try:
        await member.send(f"You have been {action} from {i.guild.name}. Reason: {reason}")
    except discord.Forbidden:
        pass
    if action == "banned":
        await member.ban(reason=reason)
    else:
        await member.kick(reason=reason)
    await post(i.guild, "log_channel", embed=embed(f"Member {action}", f"{member} by {i.user.mention}\n{reason}", 0xE53E3E))
    await i.followup.send(f"{member} has been {action}.", ephemeral=True)

@tree.command(description="Ban a member")
@app_commands.default_permissions(ban_members=True)
@app_commands.checks.has_permissions(ban_members=True)
async def ban(i: discord.Interaction, member: discord.Member, reason: str):
    await punish(i, member, reason, "banned")

@tree.command(description="Kick a member")
@app_commands.default_permissions(kick_members=True)
@app_commands.checks.has_permissions(kick_members=True)
async def kick(i: discord.Interaction, member: discord.Member, reason: str):
    await punish(i, member, reason, "kicked")

@tree.command(description="Unban by user ID")
@app_commands.checks.has_permissions(ban_members=True)
async def unban(i: discord.Interaction, user_id: str):
    await i.guild.unban(discord.Object(id=int(user_id)))
    await reply(i, "Unbanned.")

@tree.command(description="Give a timeout")
@app_commands.checks.has_permissions(moderate_members=True)
async def timeout(i: discord.Interaction, member: discord.Member, minutes: app_commands.Range[int, 1, 40320], reason: str):
    if not outranks(i.user, member):
        return await reply(i, "The role hierarchy doesn't allow that.")
    await member.timeout(dt.timedelta(minutes=minutes), reason=reason)
    await reply(i, "Timeout given.")

@tree.command(description="Delete messages")
@app_commands.checks.has_permissions(manage_messages=True)
async def clear(i: discord.Interaction, amount: app_commands.Range[int, 1, 100]):
    await i.response.defer(ephemeral=True)
    deleted = await i.channel.purge(limit=amount)
    await i.followup.send(f"Deleted {len(deleted)} messages.", ephemeral=True)

@tree.command(name="ticket-panel", description="Send the ticket panel")
@admin_only
async def ticket_panel(i: discord.Interaction):
    await send_panel(i.channel, "ticket")
    await reply(i, "Sent.")

@tree.command(name="application-panel", description="Send the application panel")
@admin_only
async def apply_panel(i: discord.Interaction):
    await send_panel(i.channel, "apply")
    await reply(i, "Sent.")

# ---------- Roles ----------
ACCENT_ADD, ACCENT_REMOVE, ACCENT_CREATE = 0x57F287, 0xED4245, 0x5865F2
EPHEMERAL_REPLY = False  # for success replies; errors are only visible to the user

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
        return "That role is managed by an integration and can't be changed."
    if role.is_default():
        return "@everyone can't be added or removed."
    if role >= i.guild.me.top_role:
        return "I can't manage a role that is higher than or equal to my highest role."
    if i.user.id != i.guild.owner_id and role >= i.user.top_role:
        return "You can't manage a role that is higher than or equal to your highest role."
    return None

role_group = app_commands.Group(name="role", description="Manage roles", guild_only=True,
                                default_permissions=discord.Permissions(manage_roles=True))

async def change_role(i, user, role, adding):
    failed = "Role Add Failed" if adding else "Role Remove Failed"
    if not isinstance(user, discord.Member):
        return await respond(i, failed, "That user is not in this server.", ACCENT_REMOVE, True)
    error = role_manage_error(i, role)
    if not error and (user.get_role(role.id) is not None) == adding:
        error = "That member already has this role." if adding else "That member doesn't have this role."
    if error:
        return await respond(i, failed, error, ACCENT_REMOVE, True)
    action = user.add_roles if adding else user.remove_roles
    await action(role, reason=f"/role by {i.user}")
    title = "Role Added" if adding else "Role Removed"
    color = ACCENT_ADD if adding else ACCENT_REMOVE
    body = f"**Member:** {user.mention}\n**Role:** {role.mention}\n**By:** {i.user.mention}"
    await respond(i, title, body, color)
    await send_log(i.guild, title, body, color)

@role_group.command(name="add", description="Give a member a role")
@app_commands.checks.has_permissions(manage_roles=True)
async def role_add(i: discord.Interaction, user: discord.Member | discord.User, role: discord.Role):
    await change_role(i, user, role, True)

@role_group.command(name="remove", description="Remove a role from a member")
@app_commands.checks.has_permissions(manage_roles=True)
async def role_remove(i: discord.Interaction, user: discord.Member | discord.User, role: discord.Role):
    await change_role(i, user, role, False)

@role_group.command(name="create", description="Create a new role")
@app_commands.describe(color="e.g. #FF0000 or 0xFF0000")
@app_commands.checks.has_permissions(manage_roles=True)
async def role_create(i: discord.Interaction, name: app_commands.Range[str, 1, 100], color: str | None = None):
    value = parse_color(color) if color else 0
    if value is None:
        return await respond(i, "Role Create Failed", "Invalid color. Use e.g. #FF0000.", ACCENT_REMOVE, True)
    role = await i.guild.create_role(name=name, colour=discord.Colour(value), reason=f"/role by {i.user}")
    body = f"**Role:** {role.mention}\n**By:** {i.user.mention}"
    await respond(i, "Role Created", body, ACCENT_CREATE)
    await send_log(i.guild, "Role Created", body, ACCENT_CREATE)

tree.add_command(role_group)

# ---------- ERLC ----------
@tree.command(description="Send a session message")
@app_commands.choices(status=[app_commands.Choice(name=n, value=n) for n in ("poll", "start", "end")])
@staff_only
async def session(i: discord.Interaction, status: str):
    ch = i.guild.get_channel(cfg("session_channel") or 0)
    if not ch:
        return await reply(i, "Run /setup first.")
    msg = await ch.send(embed=embed(txt(f"{status}_title"), txt(f"{status}_text")))
    if status == "poll":
        await msg.add_reaction("✅")
    await reply(i, "Sent.")

@tree.command(description="Start or end your shift")
@staff_only
async def shift(i: discord.Interaction):
    uid = str(i.user.id)
    start = DATA["shifts"].pop(uid, None)
    if start is None:
        DATA["shifts"][uid] = time.time()
        text = "🟢 Shift started."
    else:
        mins = int((time.time() - start) / 60)
        DATA["totals"][uid] = DATA["totals"].get(uid, 0) + mins
        text = f"🔴 Shift ended: {mins} min. Total: {DATA['totals'][uid]} min."
    save()
    await reply(i, text)
    await post(i.guild, "log_channel", content=f"{i.user}: {text}")

@tree.command(description="Request a leave of absence (LOA)")
@staff_only
async def loa(i: discord.Interaction, days: app_commands.Range[int, 1, 90], reason: str):
    await post(i.guild, "log_channel", embed=embed("📅 LOA request", f"{i.user.mention}: {days} days\n{reason}"))
    await reply(i, "Sent to management.")

async def erlc(method, url, **kwargs):
    if not ERLC_KEY:
        return 0, {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
        async with s.request(method, url, headers={"server-key": ERLC_KEY}, **kwargs) as r:
            return r.status, await r.json(content_type=None)

@tree.command(name="erlc-status", description="Show the ERLC server status")
async def erlc_status(i: discord.Interaction):
    await i.response.defer()
    status, d = await erlc("GET", ERLC_API + "?Players=true")
    if status != 200:
        return await i.followup.send(f"Couldn't fetch data (error {status}).")
    names = "\n".join(f"{p['Player'].split(':')[0]} ({p['Team']})" for p in d.get("Players", []))
    e = embed(d["Name"], names[:4000] or "No players online.")
    e.add_field(name="Players", value=f"{d['CurrentPlayers']}/{d['MaxPlayers']}")
    e.add_field(name="Join code", value=d.get("JoinKey", "?"))
    await i.followup.send(embed=e)

@tree.command(name="erlc-command", description="Run an in-game command, e.g. :h Hello")
@admin_only
async def erlc_command(i: discord.Interaction, command: str):
    await i.response.defer(ephemeral=True)
    status, _ = await erlc("POST", ERLC_API + "/command", json={"command": command})
    await i.followup.send("Done ✅" if status == 200 else f"Error {status}.", ephemeral=True)
    await post(i.guild, "log_channel", content=f"{i.user} ran `{command[:200]}` (status {status})")

@tree.error
async def on_error(i: discord.Interaction, error):
    if is_disabled(i):
        message = "That command is turned off."
    elif isinstance(error, app_commands.CheckFailure):
        message = "You don't have access to that command."
    else:
        print(repr(error))
        message = "Something went wrong. Check the bot's permissions and the console."
    if i.response.is_done():
        await i.followup.send(message, ephemeral=True)
    else:
        await reply(i, message)

bot.run(TOKEN)
