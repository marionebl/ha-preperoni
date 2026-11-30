"""Constants for Preperoni."""

import re

DOMAIN = "preperoni"
SIGNAL_UPDATE = "preperoni_update"
# Photos are served by HA at /local/ from /config/www.
PHOTO_DIR = "www/preperoni/img"
PHOTO_URL = "/local/preperoni/img"
# Source photos of photo-imported recipes: <dir>/<recipe id>/<n>.jpg.
SOURCE_DIR = "www/preperoni/src"
SOURCE_URL = "/local/preperoni/src"
DEFAULT_PORTIONS = 4
CARRY_FROM = "2026-11-07"
SEGMENT = re.compile(r"^[A-Za-z0-9_\-.~:@+]{1,200}$")
# Cookit add-on (marionebl/cookit-addon); tests mock this base URL.
COOKIT_ADDON_URL = "http://local-cookit:8099"
COOKIT_HOST = "home-connect.recipes"
# Every LLM call goes through ai_task.generate_data on this entity.
AI_TASK_ENTITY = "ai_task.home_claude_ai_task"
# Sidebar panel: the web app in an iframe, signed in via the HA frontend token.
APP_URL = "https://preperoni-gamma.vercel.app"
PANEL_PATH = "meal-plan"
PANEL_MODULE_URL = "/preperoni_panel/preperoni-panel.js"
