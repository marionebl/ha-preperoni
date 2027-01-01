"""Constants for Preperoni."""

DOMAIN = "preperoni"
SIGNAL_UPDATE = "preperoni_update"
# The Preperoni app on the internal network of the Home Assistant apps.
SERVER_URL = "http://local-preperoni:8098"
# The photos can be downloaded again, so they are in /media, outside the backup.
# The address is below /local: a longer path wins over the folder /config/www.
PHOTO_SUBDIR = "preperoni/img"
PHOTO_URL = "/local/preperoni/img"
# The app puts pictures for one AI task here.
ATTACHMENT_SUBDIR = "preperoni/tmp"
AI_TASK_ENTITY = "ai_task.home_claude_ai_task"
# Sidebar panel: the web app in an iframe, signed in with the token of the frontend.
APP_URL = "https://preperoni-gamma.vercel.app"
PANEL_PATH = "meal-plan"
PANEL_MODULE_URL = "/preperoni_panel/preperoni-panel.js"
