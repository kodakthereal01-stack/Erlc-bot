"""Everything the dashboard can change, with its default."""

# key: (group, label, default, max length)
TEXTS = {
    "welcome_title": ("Welcome message", "Title", "Welcome! 👋", 256),
    "welcome_text": ("Welcome message", "Message", "Welcome {member} to **{server}**!\nYou are member #{count}.", 2000),
    "ticket_title": ("Ticket panel", "Title", "Support", 256),
    "ticket_text": ("Ticket panel", "Message", "Press the button to open a ticket.", 2000),
    "ticket_button": ("Ticket panel", "Button label", "Open ticket", 80),
    "ticket_open": ("Ticket panel", "First message in a new ticket", "{member} describe your problem and staff will help you.", 1500),
    "apply_title": ("Application panel", "Title", "Become staff", 256),
    "apply_text": ("Application panel", "Message", "Press the button to apply.", 2000),
    "apply_button": ("Application panel", "Button label", "Apply", 80),
    "apply_form": ("Application panel", "Form title", "Staff Application", 45),
    "poll_title": ("Session messages", "Poll title", "🗳️ Session poll", 256),
    "poll_text": ("Session messages", "Poll message", "React with ✅ if you want to join.", 2000),
    "start_title": ("Session messages", "Start title", "🟢 The session has started", 256),
    "start_text": ("Session messages", "Start message", "Join the server now!", 2000),
    "end_title": ("Session messages", "End title", "🔴 The session has ended", 256),
    "end_text": ("Session messages", "End message", "Thanks for today!", 2000),
}

# Application form questions. Discord allows at most 5, with labels of 45 characters.
QUESTIONS = [
    {"label": "How old are you?", "long": False},
    {"label": "Roblox username", "long": False},
    {"label": "Your experience", "long": True},
    {"label": "Why do you want to be staff?", "long": True},
    {"label": "A player is RDMing. What do you do?", "long": True},
]

# key: (label, kind)
SERVER = {
    "staff_role": ("Staff role", "role"),
    "hr_role": ("HR role", "role"),
    "join_role": ("Role given on join", "role"),
    "welcome_channel": ("Welcome channel", "text"),
    "log_channel": ("Log channel", "text"),
    "application_channel": ("Applications channel", "text"),
    "promo_channel": ("Promotions channel", "text"),
    "infract_channel": ("Infractions channel", "text"),
    "session_channel": ("Sessions channel", "text"),
    "ticket_category": ("Ticket category", "category"),
}

COLOR = "#2B6CB0"
