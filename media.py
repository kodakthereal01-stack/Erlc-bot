"""Pictures, and the boxed message layout with a picture above and below the text."""
import os, re, secrets
import discord

MAX_BYTES = 8 * 1024 * 1024
SLOTS = [f"{place}_{side}" for place in ("welcome", "ticket", "apply", "session") for side in ("top", "bottom")]
NAME = re.compile(r"[0-9a-f]{24}\.(png|jpg|gif|webp)")

def extension(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None

def store(folder, data):
    """Saves a picture and returns its name, or None if it isn't a picture we accept."""
    ext = extension(data)
    if not ext or len(data) > MAX_BYTES:
        return None
    os.makedirs(folder, exist_ok=True)
    name = f"{secrets.token_hex(12)}.{ext}"
    with open(os.path.join(folder, name), "wb") as f:
        f.write(data)
    return name

def valid(folder, value):
    """A picture setting is empty, a web link, or the name of an uploaded file."""
    if not value:
        return True
    if value.startswith("https://"):
        return len(value) <= 500 and not any(c.isspace() for c in value)
    return bool(NAME.fullmatch(value)) and os.path.isfile(os.path.join(folder, value))

def card(folder, title="", body="", accent=None, top="", bottom="", button=None, thumbnail=None):
    """Returns (view, files) ready for send(view=view, files=files)."""
    files, parts = [], []

    def picture(value, side):
        if not value or not valid(folder, value):
            return None
        if value.startswith("https://"):
            return discord.ui.MediaGallery(discord.MediaGalleryItem(value))
        filename = f"{side}-{value}"  # keeps names apart when both pictures are the same upload
        files.append(discord.File(os.path.join(folder, value), filename=filename))
        return discord.ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{filename}"))

    above, below = picture(top, "top"), picture(bottom, "bottom")
    if above:
        parts += [above, discord.ui.Separator()]
    # Discord allows 4000 characters of text in one of these messages.
    text = "\n".join(filter(None, [f"## {title[:256]}" if title else "", body[:3700]]))
    if text:
        block = discord.ui.TextDisplay(text)
        parts.append(discord.ui.Section(block, accessory=discord.ui.Thumbnail(thumbnail)) if thumbnail else block)
    if button:
        parts.append(discord.ui.ActionRow(button))
    if below:
        parts += [discord.ui.Separator(), below]
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*parts, accent_color=accent))
    return view, files
