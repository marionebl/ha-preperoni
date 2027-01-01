# Preperoni

Home Assistant custom integration for the Preperoni meal planner: services, sensors, the
"Meal plan" panel and the access for e-ink apps. Other integrations (for example
`food_intake`) read recipes through its services.

Since 1.0.0 the data and the rules are in the **Preperoni app** (the Rust server in
`ha-app/` of the meal planner, as a Home Assistant app). The integration connects to it at
`http://local-preperoni:8098`, passes the requests on, and runs the AI tasks of the app.
Without the app, the integration waits and tries again.

## Install (HACS)

1. Install the Preperoni app, but do not start it.
2. HACS > Integrations > three-dot menu > Custom repositories.
3. Add `https://github.com/marionebl/ha-preperoni` as category *Integration*.
4. Install Preperoni, restart Home Assistant.
5. Start the app.
6. Settings > Devices & services > Add integration > Preperoni (single instance, no fields).

The order matters for an update from 0.x: that version saves its last changes when Home
Assistant stops, and the app copies the documents and the paired tablets at its first start.
The old files stay. To go back, install 0.14.0 again: it opens its data from before the update.

## Storage

The app keeps the documents at `<collection>/<doc_id>` (segments `[A-Za-z0-9_\-.~:@+]{1,200}`),
one file per collection. Every write bumps a global `rev`; deletions are kept as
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
| `publish_cookit` | `recipe_id`, `unpublish=false` | `{sourceId, deeplink}` (`{}` when unpublishing); uploads through the Cookit add-on and stores `cookit_ugr` in `patches/<recipe_id>`; an unchanged recipe is returned without a new upload, a changed one replaces its upload |
| `parse_photo` | `kind` (`recipe`), `images` (1 to 4 base64 JPEG strings, 4 MB each) | recipe fields; writes nothing |

Recipe views are computed from `chunks/<n>` (`recipes` list), `patches/<recipe_id>`
(merged over the recipe; a patch with a title and no chunk recipe is a new recipe) and
`state/overlay` (`liked`, `removed`, `servings`, `prefs.portions`). Plans come from
`plans/<year>-<week>`; today's choice from `state/today`.

## E-ink apps

A tablet has no Home Assistant login. It pairs with a code (device flow, RFC 8628) and gets a token
of its own. With `Authorization: Bearer <token>` it can read the recipes and the week, and can edit
a recipe through the AI task. The token opens nothing else. `<path>` is `/api/preperoni/device/paired`.

1. `POST /api/preperoni/pair/code` with `{"client_id": "kindle" | "remarkable"}` gives `device_code`, `user_code`,
   `verification_uri`, `expires_in` and `interval`.
2. A person who is signed in to Home Assistant types the code at `/meal-plan?pair`. The same page lists and
   removes the paired tablets. A second pairing of the same tablet ends its old token.
3. `POST /api/preperoni/pair/token` with `{"device_code"}` gives `authorization_pending` or `expired_token` (400), or
   `access_token`.

The app stores only the hash of a token. A request with an unknown token gets 401. While the app does not run,
each request gets 404, so that a tablet keeps its token.

| Request | Answer |
| --- | --- |
| `GET <path>` | all recipes, the week and today; `ETag` and gzip |
| `GET <path>/picture/<recipe_id>/<key>?w=&h=` | the photo of a recipe or a step, cropped to the size, in 16 grays (PNG) |
| `POST <path>/ink/<recipe_id>?portions=` | body: a PNG of the page with new handwriting in black. One JSON object a line: `{reply}` as soon as it is written, then `{result: {reply, changed}}` or `{error}`. An edit is saved to `patches/<recipe_id>`, as in the recipe chat of the web app |
| `POST <path>/text` | body: a PNG with handwriting for a text field. `{text}`, or 502 with `{error}` |
| `POST <path>/cookit/<recipe_id>/convert` | writes the steps for the Cookit (`cookit_convert`): `{unsuitable}` (a reason or null), or 502 with `{error}` |
| `POST <path>/cookit/<recipe_id>/send` | uploads the recipe (`publish_cookit`): `{link}`, or 502 with `{error}` |
| `POST <path>/translate/<recipe_id>` | translates the recipe (`{}`, or 502 with `{error}`); the document then has German and English in `texts`, and the language of the steps in `language` |
| `POST <path>/undo/<recipe_id>` | takes back the last edit (204), or 409 when there is none or a newer edit exists |

Translations are stored in `recipe_texts/<recipe_id>` and used while they match the recipe. A request
for the document also starts the translation of this week's recipes that have none.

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

The WebSocket command `preperoni/chat` accepts `kind` and `context`. Each subscriber receives only the text fragments from its own AI task.
The client previews complete items as they arrive. The final `result` event supplies the full edit for validation.
An unsubscribe cancels the request. The `preperoni.chat` service still returns a single response.

`prep_guide`, `cookit_convert` and `parse_photo` call `ai_task.generate_data` on
`ai_task.home_claude_ai_task` (Anthropic integration). They fail with an error when that
entity is missing or the call fails. `parse_photo` saves the images briefly to
`<media>/preperoni/tmp/` (the `local` media dir, else `/config/media`), passes them as
`media-source://` attachments and deletes them afterwards. `prep_guide` uses
`state/overlay` `prefs.portions` and `prefs.cookitPrep` (default on).

## Photo cache

Downloaded recipe photos are stored in `/media/preperoni/img` (the `local` media folder) and still served at `/local/preperoni/img/<name>`. `/media` is not part of a Home Assistant backup, so the cache stays out of it; after a restore, run `download_photos` to fill it again. Source photos of photo-imported recipes stay in `/config/www/preperoni/src` and are backed up.

## Entities

- `sensor.preperoni_recipes`: recipe count; attributes `rev`, `updated_at`, `photos_done`, `photos_total`, `photos_failed`.
- `sensor.preperoni_week`: ISO week; attributes `recipes`, `portions`, `note`.
- `sensor.preperoni_today`: title of today's recipe; attributes `recipe_id`, `title`, `servings` (portions), `ingredients` (scaled), `image_url`, `week`.
- `image.preperoni_today`: today's photo.

## Tests

`pytest` runs the integration with a fake app, and `node --test tests/js/*.mjs` tests the panel.
The rules have their tests in the repository of the app.
