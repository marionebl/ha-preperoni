# Preperoni

Home Assistant custom integration that is the source of truth for the Preperoni
meal planner: recipes, meal plans and the page's other documents, plus recipe photos.
Other integrations (for example `food_intake`) read recipes through its services.

## Install (HACS)

1. HACS > Integrations > three-dot menu > Custom repositories.
2. Add `https://github.com/marionebl/ha-preperoni` as category *Integration*.
3. Install Preperoni, restart Home Assistant.
4. Settings > Devices & services > Add integration > Preperoni (single instance, no fields).

## Storage

Documents live at `<collection>/<doc_id>` (segments `[A-Za-z0-9_\-.~:@+]{1,200}`), one
HA store per collection. Every write bumps a global `rev`; deletions are kept as
tombstones so a client can sync with `changes`. The `images` collection is not stored.

## Services

| Service | Data | Response |
|---|---|---|
| `doc_get` | `path` | `{exists, data, rev}` |
| `doc_set` / `doc_update` (shallow merge) | `path`, `data` | `{rev}` |
| `doc_delete` | `path` | `{rev}` |
| `doc_list` | `collection`, `offset=0`, `limit=100` (max 200) | `{docs: [{id, data, rev}], total, rev}` |
| `changes` | `since_rev`, `limit_bytes=500000` | `{rev, changes: [{path, data or null, rev}], more}` |
| `search` | `query`, `tags?`, `limit=20` | `{recipes: [{id, title, servings, ingredients}]}` |
| `get_recipe` | `recipe_id` | `{recipe}` (adds `photo` when downloaded) |
| `import_url` | `url`, `dry_run=false` | `{recipe, existing}` (see below) |
| `cookit_recipes` | `keyword` (`favorite`, `mycookbook`, `myrecipes`; default `favorite`) | `{recipes: [{source_id, title, image_url, url, recipe_id}], total}`; lists the saved Cookit recipes through the add-on (0.3.3 or later). `url` is the canonical link to pass to `import_url`; `recipe_id` is set when that recipe is already imported |
| `download_photos` | none | starts a background download to `/media/preperoni/img/` (served at `/local/preperoni/img/`) |
| `prep_guide` | `week` (e.g. `2026-49`) | the guide `{phases, recipeIds, sig, createdAt}`, also written to `guides/<week>` |
| `cookit_convert` | `recipe_id` | `{cookit_steps, normal_steps, cookit_native, cookit_unsuitable, cookit_unsuitable_reason}`, also merged into `patches/<recipe_id>` |
| `publish_cookit` | `recipe_id`, `unpublish=false` | `{sourceId, deeplink}` (`{}` when unpublishing); uploads through the Cookit add-on and stores `cookit_ugr` in `patches/<recipe_id>`; an already published recipe is returned without a new upload |
| `cook_step` | `action` (`next`, `back`, `repeat`, `start`, `stop`), `recipe_id`, `mode`, `step` (start only) | `{recipe_id, recipe_title, mode, step, number, total, text, speech}`; moves the shared cook session `state/cook` (`by: voice`); `sensor.preperoni_cook_step` shows `3/12` or `idle`. While a session runs and the recipe is published to Cookit, the add-on's `/api/state` is read every 10 s (up to 30 min without a matching program) and its step moves the session |
| `parse_photo` | `kind` (`recipe`), `images` (1 to 4 base64 JPEG strings, 4 MB each) | recipe fields; writes nothing |

Recipe views are computed from `chunks/<n>` (`recipes` list), `patches/<recipe_id>`
(merged over the recipe; a patch with a title and no chunk recipe is a new recipe) and
`state/overlay` (`liked`, `removed`, `servings`, `prefs.portions`). Plans come from
`plans/<year>-<week>`; today's choice from `state/today`.

### Cook steps by voice (Assist and Siri)

Add this automation in HA. It answers in Assist with the new step.

```yaml
alias: "Preperoni: cook steps by voice"
mode: queued
triggers:
  - trigger: conversation
    command: ["nächster Schritt", "weiter", "next step"]
    id: next
  - trigger: conversation
    command: ["Schritt zurück", "vorheriger Schritt", "previous step"]
    id: back
  - trigger: conversation
    command: ["Schritt wiederholen", "welcher Schritt", "repeat step"]
    id: repeat
actions:
  - if:
      - condition: state
        entity_id: sensor.preperoni_cook_step
        state: idle
    then:
      - set_conversation_response: "Gerade wird kein Rezept gekocht."
    else:
      - action: preperoni.cook_step
        data:
          action: "{{ trigger.id }}"
        response_variable: result
      - set_conversation_response: "{{ result.speech }}"
```

Siri: in the Shortcuts app, make a shortcut named "Nächster Schritt" with the
Home Assistant action "Assist" and the text "nächster Schritt", then "Speak Text"
with the Assist result. Do the same for "Schritt zurück" and "Schritt wiederholen".

## Recipe import

`import_url` returns the existing recipe (`existing: true`, nothing written) when the
normalised URL is already known. Otherwise it builds a recipe and, unless `dry_run`,
stores it as `patches/<id>`. Order of sources:

0. Canonical Cookit links (`https://eu.services.home-connect.com/discover-webapp/recipes/<sourceId>`): no page fetch, the add-on gives the recipe. A recipe with the same `cookit_source_id` counts as existing.
1. Cookit links (`home-connect.recipes`): the page gives the source id, the Cookit add-on
   (`http://local-cookit:8099/api/recipes/<id>`) gives the recipe. It must be connected.
2. schema.org JSON-LD `Recipe` on the page (also inside `@graph`).
3. Otherwise `ai_task.generate_data` on `ai_task.home_claude_ai_task` reads the page text.
### LLM services

`prep_guide`, `cookit_convert` and `parse_photo` call `ai_task.generate_data` on
`ai_task.home_claude_ai_task` (Anthropic integration). They fail with an error when that
entity is missing or the call fails. `parse_photo` saves the images briefly to
`<media>/preperoni/tmp/` (the `local` media dir, else `/config/media`), passes them as
`media-source://` attachments and deletes them afterwards. `prep_guide` uses
`state/overlay` `prefs.portions` and `prefs.cookitPrep` (default on).

## Photo cache

Downloaded recipe photos are stored in `/media/preperoni/img` (the `local` media folder) and still served at `/local/preperoni/img/<name>`. `/media` is not part of a Home Assistant backup, so the cache stays out of it; after a restore, run `download_photos` to fill it again. Source photos of photo-imported recipes stay in `/config/www/preperoni/src` and are backed up. Photos left in `/config/www/preperoni/img` by an older version are moved to `/media` once at start, in the background.

## Entities

- `sensor.preperoni_recipes`: recipe count; attributes `rev`, `updated_at`, `photos_done`, `photos_total`, `photos_failed`.
- `sensor.preperoni_week`: ISO week; attributes `recipes`, `portions`, `note`.
- `sensor.preperoni_today`: title of today's recipe; attributes `recipe_id`, `title`, `servings` (portions), `ingredients` (scaled), `image_url`, `week`.
- `image.preperoni_today`: today's photo.
