"""Constants for Preperoni."""

import re

DOMAIN = "preperoni"
SIGNAL_UPDATE = "preperoni_update"
# The photo cache is re-creatable (download_photos), so it lives in /media,
# outside the HA backup. The URL stays under /local: the integration registers
# its own static path for it, which wins over the /config/www resource.
PHOTO_SUBDIR = "preperoni/img"
PHOTO_URL = "/local/preperoni/img"
# Before 0.4.0 the cache was in /config/www; moved to /media at start.
OLD_PHOTO_DIR = "www/preperoni/img"
# Source photos of photo-imported recipes: <dir>/<recipe id>/<n>.jpg.
SOURCE_DIR = "www/preperoni/src"
SOURCE_URL = "/local/preperoni/src"
DEFAULT_PORTIONS = 4
CARRY_FROM = "2026-11-07"
SEGMENT = re.compile(r"^[A-Za-z0-9_\-.~:@+]{1,200}$")
# Cookit add-on (marionebl/cookit-addon); tests mock this base URL.
COOKIT_ADDON_URL = "http://local-cookit:8099"
COOKIT_HOST = "home-connect.recipes"
# A real page of the Home Connect discover web app; the id is the Cookit source id.
COOKIT_RECIPE_URL = "https://eu.services.home-connect.com/discover-webapp/recipes/"
COOKIT_KEYWORDS = ["favorite", "mycookbook", "myrecipes"]
# Every LLM call goes through ai_task.generate_data on this entity.
AI_TASK_ENTITY = "ai_task.home_claude_ai_task"
# Sidebar panel: the web app in an iframe, signed in via the HA frontend token.
APP_URL = "https://preperoni-gamma.vercel.app"
PANEL_PATH = "meal-plan"
PANEL_MODULE_URL = "/preperoni_panel/preperoni-panel.js"
