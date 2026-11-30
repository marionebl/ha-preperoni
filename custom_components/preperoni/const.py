"""Constants for Preperoni."""

import re

DOMAIN = "preperoni"
SIGNAL_UPDATE = "preperoni_update"
# Photos are served by HA at /local/ from /config/www.
PHOTO_DIR = "www/preperoni/img"
PHOTO_URL = "/local/preperoni/img"
DEFAULT_PORTIONS = 4
CARRY_FROM = "2026-11-07"
SEGMENT = re.compile(r"^[A-Za-z0-9_\-.~:@+]{1,200}$")
# Cookit add-on (marionebl/cookit-addon); tests mock this base URL.
COOKIT_ADDON_URL = "http://local-cookit:8099"
COOKIT_HOST = "home-connect.recipes"
# Every LLM call goes through ai_task.generate_data on this entity.
AI_TASK_ENTITY = "ai_task.home_claude_ai_task"
