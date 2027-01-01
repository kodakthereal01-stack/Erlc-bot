"""ERLC Discord bot.  Requires: pip install "discord.py>=2.6" python-dotenv aiohttp"""
import json, os, re, time, datetime as dt
import aiohttp, discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
import dashboard, media, settings

load_dotenv()
TOKEN = os.environ["DISCORD_TOKEN"]
ERLC_KEY = os.getenv("ERLC_SERVER_KEY")
ERLC_API = "https://api.erlc.gg/v2/server"
# On Railway, a volume keeps settings across deploys.
DATA_FILE = os.path.join(os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "."), "data.json")
NO_PING = discord.AllowedMentions.none()
PING_USERS = discord.AllowedMentions(everyone=False, roles=False, users=True)
IMAGE_DIR = os.path.join(os.path.dirname(DATA_FILE), "images")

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
    # One pass, so braces typed into a reason or message are left alone.
    return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m[1], m[0])), value)

def color(key="default"):
    saved = DATA.get("colors", {}).get(key) or (DATA.get("color") if key == "default" else None)
    return int((saved or settings.COLORS[key][1])[1:], 16)

def questions():
    return DATA.get("questions") or settings.QUESTIONS

def infraction_types():
    return DATA.get("infraction_types") or settings.INFRACTION_TYPES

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

def embed(title, body="", accent=None):
    return discord.Embed(title=title[:256], description=body[:4096], color=color() if accent is None else accent,
                         timestamp=discord.utils.utcnow())

def staff_embed(guild, member, title, body, accent, fields):
    """The layout for promotions and infractions. Empty fields are left out."""
    e = embed(title, body, accent)
    icon = guild.icon.url if guild.icon else None
    e.set_author(name=guild.name, icon_url=icon)
    e.set_thumbnail(url=member.display_avatar.url)
    for key, value, inline in fields:
        if value:
            e.add_field(name=txt(key), value=value, inline=inline)
    return e

def card(title="", body="", accent=None, place=None, top="", bottom="", **extra):
    """A boxed message; `place` picks the pictures saved for it in the dashboard."""
    if place:
        images = DATA.get("images", {})
        top, bottom = images.get(f"{place}_top", ""), images.get(f"{place}_bottom", "")
    return media.card(IMAGE_DIR, title, body, color() if accent is None else accent, top, bottom, **extra)

async def send_card(target, *args, mentions=NO_PING, **kwargs):
    view, files = card(*args, **kwargs)
    return await target.send(view=view, files=files, allowed_mentions=mentions)

async def post(guild, key, **kwargs):
    ch = guild.get_channel(cfg(key) or 0)
    if ch:
        await ch.send(**kwargs)
    return ch

async def reply(i, text):
    await i.response.send_message(text[:2000], ephemeral=True, allowed_mentions=NO_PING)

# ---------- Tickets ----------
class CloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.children[0].label = txt("ticket_close_button")

    @discord.ui.button(label="Close ticket", style=discord.ButtonStyle.danger, custom_id="ticket:close")
    async def close(self, i: discord.Interaction, _):
        if not (is_staff(i.user) or i.channel.topic == str(i.user.id)):
            return await reply(i, txt("ticket_denied"))
        await i.response.defer()
        lines = [f"[{m.created_at:%d-%m %H:%M}] {m.author}: {m.content}"
                 async for m in i.channel.history(limit=None, oldest_first=True)]
        path = f"ticket-{i.channel.id}.txt"
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        await post(i.guild, "log_channel", content=txt("ticket_log", user=i.user), file=discord.File(path),
                   allowed_mentions=NO_PING)
        os.remove(path)
        await i.channel.delete()

class TicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.children[0].label = txt("ticket_button")

    @discord.ui.button(label="Open ticket", custom_id="ticket:open")
    async def open(self, i: discord.Interaction, _):
        g = i.guild
        if any(c.topic == str(i.user.id) for c in g.text_channels):
            return await reply(i, txt("ticket_exists"))
        await i.response.defer(ephemeral=True)
        ow = {g.default_role: discord.PermissionOverwrite(view_channel=False),
              i.user: discord.PermissionOverwrite(view_channel=True, send_messages=True),
              g.me: discord.PermissionOverwrite(view_channel=True, send_messages=True)}
        role = g.get_role(cfg("staff_role") or 0)
        if role:
            ow[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
        ch = await g.create_text_channel(txt("ticket_channel", user=i.user.name)[:100], overwrites=ow,
                                         category=g.get_channel(cfg("ticket_category") or 0),
                                         topic=str(i.user.id))
        await ch.send(txt("ticket_open", member=i.user.mention), view=CloseView())
        await i.followup.send(txt("ticket_created", channel=ch.mention), ephemeral=True)

# ---------- Applications ----------
PER_STEP = 5  # Discord's limit for one form

class Application:
    """Answers collected across the steps of one person's form."""
    def __init__(self):
        self.questions = list(questions())
        self.answers = []

class ApplyModal(discord.ui.Modal):
    def __init__(self, application):
        self.application, self.start = application, len(application.answers)
        self.pages = -(-len(application.questions) // PER_STEP)
        title = txt("apply_form")[:38]
        if self.pages > 1:
            title += f" ({self.start // PER_STEP + 1}/{self.pages})"
        super().__init__(title=title)
        for q in application.questions[self.start:self.start + PER_STEP]:
            self.add_item(discord.ui.TextInput(
                label=q["label"], max_length=900 if q["long"] else 100,
                style=discord.TextStyle.paragraph if q["long"] else discord.TextStyle.short))

    async def on_submit(self, i: discord.Interaction):
        app = self.application
        if len(app.answers) != self.start:
            return await reply(i, txt("apply_stale"))
        app.answers += [(item.label, item.value) for item in self.children]
        if len(app.answers) < len(app.questions):
            message = txt("apply_next", page=self.start // PER_STEP + 1, pages=self.pages)
            return await i.response.send_message(message[:2000], view=ContinueView(app), ephemeral=True)
        await i.response.defer(ephemeral=True)
        sent = await post_application(i, app.answers)
        await i.followup.send(txt("apply_sent" if sent else "apply_no_channel"), ephemeral=True)

class ContinueView(discord.ui.View):
    def __init__(self, application):
        super().__init__(timeout=900)
        self.application, self.start = application, len(application.answers)
        self.children[0].label = txt("apply_continue")

    @discord.ui.button(label="Continue", style=discord.ButtonStyle.primary)
    async def resume(self, i: discord.Interaction, _):
        if len(self.application.answers) != self.start:
            return await reply(i, txt("apply_stale"))
        await i.response.send_modal(ApplyModal(self.application))

def application_embeds(user, answers):
    """Splits long applications, since Discord caps one message at 6000 characters."""
    def new():
        e = embed(txt("apply_new_title"), txt("apply_from", member=user.mention))
        e.set_footer(text=str(user.id))
        return e
    pages = [new()]
    for number, (label, value) in enumerate(answers, 1):
        name = f"{number}. {label}"
        if pages[-1].fields and len(pages[-1]) + len(name) + len(value) > 5200:
            pages.append(new())
        pages[-1].add_field(name=name, value=value, inline=False)
    return pages

async def post_application(i, answers):
    ch = i.guild.get_channel(cfg("application_channel") or 0)
    if not ch:
        return False
    pages = application_embeds(i.user, answers)
    for page in pages[:-1]:
        await ch.send(embed=page)
    await ch.send(embed=pages[-1], view=ReviewView())  # buttons go under the last part
    return True

class ReviewView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.children[0].label = txt("apply_accept")
        self.children[1].label = txt("apply_deny")

    async def decide(self, i: discord.Interaction, accepted: bool):
        if not is_hr(i.user):
            return await reply(i, txt("apply_hr_only"))
        await i.response.defer()
        e = i.message.embeds[0]
        member = i.guild.get_member(int(e.footer.text))
        word = txt("apply_accepted_word" if accepted else "apply_denied_word")
        if member:
            role = i.guild.get_role(cfg("staff_role") or 0)
            if accepted and role:
                await member.add_roles(role)
            try:
                await member.send(txt("apply_dm", server=i.guild.name, result=word)[:2000])
            except discord.Forbidden:
                pass
        e.add_field(name=txt("apply_result_label"), value=txt("apply_result", result=word, by=i.user.mention), inline=False)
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

    @discord.ui.button(label="Apply", style=discord.ButtonStyle.primary, custom_id="app:open")
    async def apply(self, i: discord.Interaction, _):
        if not i.guild.get_channel(cfg("application_channel") or 0):
            return await reply(i, txt("apply_no_channel"))
        await i.response.send_modal(ApplyModal(Application()))

# ---------- Panels ----------
async def send_panel(channel, kind):
    # Reuses the registered view's button, so panels keep working after a restart.
    original = (TicketView() if kind == "ticket" else ApplyView()).children[0]
    button = discord.ui.Button(label=original.label, style=original.style, custom_id=original.custom_id)
    button.callback = original.callback
    await send_card(channel, txt(f"{kind}_title"), txt(f"{kind}_text"), place=kind, button=button)

async def dm(member, **card_args):
    """Sends a direct message. False if the member doesn't accept them."""
    try:
        if "content" in card_args:
            await member.send(card_args["content"], allowed_mentions=NO_PING)
        else:
            await send_card(member, **card_args)
    except discord.Forbidden:
        return False
    return True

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
            await dashboard.start(dashboard.create_app(self, DATA, save, send_panel, apply_status, password,
                                                     IMAGE_DIR, send_card, dm), port)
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
    channel = member.guild.get_channel(cfg("welcome_channel") or 0)
    if channel:
        await send_card(channel, txt("welcome_title", **values), txt("welcome_text", **values), place="welcome",
                        thumbnail=member.display_avatar.url, mentions=PING_USERS)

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
    await reply(i, txt("setup_done"))

@tree.command(description="Make the bot say something")
@staff_only
async def say(i: discord.Interaction, message: str):
    await i.channel.send(message, allowed_mentions=NO_PING)
    await reply(i, txt("sent"))
    await post(i.guild, "log_channel", content=txt("say_log", user=i.user, message=message[:1600])[:2000], allowed_mentions=NO_PING)

async def read_picture(attachment):
    """Stores an uploaded attachment. Returns "" for none and None if it isn't usable."""
    if not attachment:
        return ""
    if attachment.size > media.MAX_BYTES:
        return None
    return media.store(IMAGE_DIR, await attachment.read())

@tree.command(name="embed", description="Send an embed, with pictures if you like")
@app_commands.describe(top_picture="Shown above the text", bottom_picture="Shown under the text")
@staff_only
async def embed_cmd(i: discord.Interaction, title: app_commands.Range[str, 1, 256], text: str, color: str = "",
                    top_picture: discord.Attachment | None = None, bottom_picture: discord.Attachment | None = None):
    try:
        accent = discord.Color.from_str("#" + color.lstrip("#")) if color else None
    except ValueError:
        return await reply(i, txt("bad_color"))
    await i.response.defer(ephemeral=True)
    top, bottom = await read_picture(top_picture), await read_picture(bottom_picture)
    if top is None or bottom is None:
        return await i.followup.send(txt("bad_picture"), ephemeral=True)
    await send_card(i.channel, title, text.replace("\\n", "\n"), accent, top=top, bottom=bottom)
    await i.followup.send(txt("sent"), ephemeral=True)

@tree.command(name="dm", description="Send a member a direct message")
@app_commands.describe(title="Adds a boxed layout with this heading", picture="Shown above the text")
@staff_only
async def dm_cmd(i: discord.Interaction, member: discord.Member, message: app_commands.Range[str, 1, 2000],
                 title: app_commands.Range[str, 1, 256] | None = None, picture: discord.Attachment | None = None):
    await i.response.defer(ephemeral=True)
    top = await read_picture(picture)
    if top is None:
        return await i.followup.send(txt("bad_picture"), ephemeral=True)
    body = message.replace("\\n", "\n")
    sent = await dm(member, title=title or "", body=body, top=top) if title or top else await dm(member, content=body)
    await i.followup.send(txt("dm_done" if sent else "dm_failed", user=member)[:2000], ephemeral=True)
    if sent:
        log = txt("dm_log", user=i.user, target=member, message=body[:1500])
        await post(i.guild, "log_channel", content=log[:2000], allowed_mentions=NO_PING)

@tree.command(description="Promote a staff member")
@app_commands.describe(note="Optional extra message, shown in the announcement")
@hr_only
async def promote(i: discord.Interaction, member: discord.Member, new_role: discord.Role,
                  reason: app_commands.Range[str, 1, 1000], note: app_commands.Range[str, 1, 1000] | None = None):
    if new_role >= i.user.top_role and i.user.id != i.guild.owner_id:
        return await reply(i, txt("promo_too_high"))
    await member.add_roles(new_role, reason=reason)
    values = dict(member=member.mention, role=new_role.mention, reason=reason, by=i.user.mention)
    e = staff_embed(i.guild, member, txt("promo_title", **values), txt("promo_text", **values), color("promotion"),
                    [("promo_member_label", member.mention, True), ("promo_role_label", new_role.mention, True),
                     ("promo_by_label", i.user.mention, True), ("reason_label", reason, False),
                     ("note_label", note, False)])
    await post(i.guild, "promo_channel", content=member.mention, embed=e)
    await reply(i, txt("promo_done"))

async def suggest_types(i: discord.Interaction, current: str):
    return [app_commands.Choice(name=n, value=n) for n in infraction_types() if current.lower() in n.lower()][:25]

@tree.command(description="Give a staff member an infraction")
@app_commands.autocomplete(type=suggest_types)
@app_commands.describe(note="Optional extra message, shown in the announcement")
@hr_only
async def infract(i: discord.Interaction, member: discord.Member, type: str,
                  reason: app_commands.Range[str, 1, 1000], note: app_commands.Range[str, 1, 1000] | None = None):
    if not outranks(i.user, member):
        return await reply(i, txt("infract_rank"))
    if type not in infraction_types():
        return await reply(i, txt("infract_bad_type"))
    num = DATA["next_id"]
    DATA["next_id"] += 1
    DATA["infractions"].append(dict(id=num, user=member.id, type=type, reason=reason, by=i.user.id,
                                    note=note or ""))
    save()
    values = dict(number=num, type=type, member=member.mention, reason=reason, by=i.user.mention)
    e = staff_embed(i.guild, member, txt("infract_title", **values), txt("infract_text", **values), color("infraction"),
                    [("infract_member_label", member.mention, True), ("infract_type_label", type, True),
                     ("infract_by_label", i.user.mention, True), ("reason_label", reason, False),
                     ("note_label", note, False)])
    await post(i.guild, "infract_channel", content=member.mention, embed=e)
    await reply(i, txt("infract_done"))

@tree.command(description="View or delete infractions")
@hr_only
async def infractions(i: discord.Interaction, member: discord.Member, delete_id: int | None = None):
    if delete_id is not None:
        DATA["infractions"] = [x for x in DATA["infractions"] if not (x["id"] == delete_id and x["user"] == member.id)]
        save()
    lines = "\n".join(txt("infract_line", number=x["id"], type=x["type"], reason=x["reason"])
                      + (f"\n> {txt('note_label')}: {x['note']}" if x.get("note") else "")
                      for x in DATA["infractions"] if x["user"] == member.id)
    await reply(i, lines[-1900:] or txt("infract_none"))

async def punish(i, member, reason, action):
    if not outranks(i.user, member) or not outranks(i.guild.me, member):
        return await reply(i, txt("mod_hierarchy"))
    await i.response.defer(ephemeral=True)
    try:
        await member.send(txt(f"{action}_dm", server=i.guild.name, reason=reason)[:2000])
    except discord.Forbidden:
        pass
    if action == "ban":
        await member.ban(reason=reason)
    else:
        await member.kick(reason=reason)
    log = embed(txt(f"{action}_title"), txt("mod_log", user=member, by=i.user.mention, reason=reason), color("moderation"))
    await post(i.guild, "log_channel", embed=log)
    await i.followup.send(txt(f"{action}_done", user=member), ephemeral=True)

@tree.command(description="Ban a member")
@app_commands.default_permissions(ban_members=True)
@app_commands.checks.has_permissions(ban_members=True)
async def ban(i: discord.Interaction, member: discord.Member, reason: str):
    await punish(i, member, reason, "ban")

@tree.command(description="Kick a member")
@app_commands.default_permissions(kick_members=True)
@app_commands.checks.has_permissions(kick_members=True)
async def kick(i: discord.Interaction, member: discord.Member, reason: str):
    await punish(i, member, reason, "kick")

@tree.command(description="Unban by user ID")
@app_commands.checks.has_permissions(ban_members=True)
async def unban(i: discord.Interaction, user_id: str):
    await i.guild.unban(discord.Object(id=int(user_id)))
    await reply(i, txt("unban_done"))

@tree.command(description="Give a timeout")
@app_commands.checks.has_permissions(moderate_members=True)
async def timeout(i: discord.Interaction, member: discord.Member, minutes: app_commands.Range[int, 1, 40320], reason: str):
    if not outranks(i.user, member):
        return await reply(i, txt("mod_hierarchy"))
    await member.timeout(dt.timedelta(minutes=minutes), reason=reason)
    await reply(i, txt("timeout_done"))

@tree.command(description="Delete messages")
@app_commands.checks.has_permissions(manage_messages=True)
async def clear(i: discord.Interaction, amount: app_commands.Range[int, 1, 100]):
    await i.response.defer(ephemeral=True)
    deleted = await i.channel.purge(limit=amount)
    await i.followup.send(txt("clear_done", count=len(deleted)), ephemeral=True)

@tree.command(name="ticket-panel", description="Send the ticket panel")
@admin_only
async def ticket_panel(i: discord.Interaction):
    await send_panel(i.channel, "ticket")
    await reply(i, txt("sent"))

@tree.command(name="application-panel", description="Send the application panel")
@admin_only
async def apply_panel(i: discord.Interaction):
    await send_panel(i.channel, "apply")
    await reply(i, txt("sent"))

# ---------- Roles ----------
EPHEMERAL_REPLY = False  # for success replies; errors are only visible to the user

def container(title, body, accent):
    view = discord.ui.LayoutView()
    view.add_item(discord.ui.Container(
        discord.ui.TextDisplay(f"## {title[:200]}"),
        discord.ui.Separator(spacing=discord.SeparatorSpacing.small),
        discord.ui.TextDisplay(body[:3500]),
        accent_color=accent))
    return view

async def respond(i, title, body, accent, ephemeral=EPHEMERAL_REPLY):
    await i.response.send_message(view=container(title, body, accent), ephemeral=ephemeral, allowed_mentions=NO_PING)

async def send_log(guild, title, body, accent):
    try:
        await post(guild, "log_channel", view=container(title, body, accent), allowed_mentions=NO_PING)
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
        return txt("role_managed")
    if role.is_default():
        return txt("role_everyone")
    if role >= i.guild.me.top_role:
        return txt("role_above_bot")
    if i.user.id != i.guild.owner_id and role >= i.user.top_role:
        return txt("role_above_you")
    return None

role_group = app_commands.Group(name="role", description="Manage roles", guild_only=True,
                                default_permissions=discord.Permissions(manage_roles=True))

async def change_role(i, user, role, adding):
    failed = txt("role_add_failed" if adding else "role_remove_failed")
    if not isinstance(user, discord.Member):
        return await respond(i, failed, txt("role_not_member"), color("role_remove"), True)
    error = role_manage_error(i, role)
    if not error and (user.get_role(role.id) is not None) == adding:
        error = txt("role_has" if adding else "role_missing")
    if error:
        return await respond(i, failed, error, color("role_remove"), True)
    action = user.add_roles if adding else user.remove_roles
    await action(role, reason=f"/role by {i.user}")
    title = txt("role_added" if adding else "role_removed")
    accent = color("role_add" if adding else "role_remove")
    body = txt("role_change", member=user.mention, role=role.mention, by=i.user.mention)
    await respond(i, title, body, accent)
    await send_log(i.guild, title, body, accent)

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
        return await respond(i, txt("role_create_failed"), txt("role_bad_color"), color("role_remove"), True)
    role = await i.guild.create_role(name=name, colour=discord.Colour(value), reason=f"/role by {i.user}")
    title, body = txt("role_created"), txt("role_create_text", role=role.mention, by=i.user.mention)
    await respond(i, title, body, color("role_create"))
    await send_log(i.guild, title, body, color("role_create"))

tree.add_command(role_group)

# ---------- ERLC ----------
@tree.command(description="Send a session message")
@app_commands.choices(status=[app_commands.Choice(name=n, value=n) for n in ("poll", "start", "end")])
@staff_only
async def session(i: discord.Interaction, status: str):
    ch = i.guild.get_channel(cfg("session_channel") or 0)
    if not ch:
        return await reply(i, txt("setup_needed"))
    msg = await send_card(ch, txt(f"{status}_title"), txt(f"{status}_text"), place="session")
    if status == "poll":
        await msg.add_reaction("✅")
    await reply(i, txt("sent"))

@tree.command(description="Start or end your shift")
@staff_only
async def shift(i: discord.Interaction):
    uid = str(i.user.id)
    start = DATA["shifts"].pop(uid, None)
    if start is None:
        DATA["shifts"][uid] = time.time()
        text = txt("shift_start")
    else:
        mins = int((time.time() - start) / 60)
        DATA["totals"][uid] = DATA["totals"].get(uid, 0) + mins
        text = txt("shift_end", minutes=mins, total=DATA["totals"][uid])
    save()
    await reply(i, text)
    await post(i.guild, "log_channel", content=txt("shift_log", user=i.user, text=text)[:2000], allowed_mentions=NO_PING)

@tree.command(description="Request a leave of absence (LOA)")
@staff_only
async def loa(i: discord.Interaction, days: app_commands.Range[int, 1, 90], reason: str):
    await post(i.guild, "log_channel", embed=embed(txt("loa_title"), txt("loa_text", member=i.user.mention, days=days, reason=reason)))
    await reply(i, txt("loa_done"))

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
        return await i.followup.send(txt("erlc_error", error=status))
    names = "\n".join(f"{p['Player'].split(':')[0]} ({p['Team']})" for p in d.get("Players", []))
    e = embed(d["Name"], names[:4000] or txt("erlc_empty"))
    e.add_field(name=txt("erlc_players"), value=f"{d['CurrentPlayers']}/{d['MaxPlayers']}")
    e.add_field(name=txt("erlc_code"), value=d.get("JoinKey", "?"))
    await i.followup.send(embed=e)

@tree.command(name="erlc-command", description="Run an in-game command, e.g. :h Hello")
@admin_only
async def erlc_command(i: discord.Interaction, command: str):
    await i.response.defer(ephemeral=True)
    status, _ = await erlc("POST", ERLC_API + "/command", json={"command": command})
    await i.followup.send(txt("erlc_done") if status == 200 else txt("erlc_failed", error=status), ephemeral=True)
    await post(i.guild, "log_channel", content=txt("erlc_log", user=i.user, command=command[:200], status=status)[:2000],
               allowed_mentions=NO_PING)

@tree.error
async def on_error(i: discord.Interaction, error):
    if is_disabled(i):
        message = txt("command_off")
    elif isinstance(error, app_commands.CheckFailure):
        message = txt("no_access")
    else:
        print(repr(error))
        message = txt("error")
    if i.response.is_done():
        await i.followup.send(message, ephemeral=True)
    else:
        await reply(i, message)

bot.run(TOKEN)
