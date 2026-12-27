# Twiggy Genie

Order food by talking, from Twiggy's own chat or from any MCP assistant. The user's diet, allergies and budget are enforced by the server, and nothing is ordered without a clear yes.

**Live app:** `https://twiggy-genie-t8sx.onrender.com` (choose "Try it as a guest")
**MCP endpoint:** `https://twiggy-genie-t8sx.onrender.com/mcp`
**REST docs:** `https://twiggy-genie-t8sx.onrender.com/docs`

![Genie adding a dish and showing the order preview](docs/screenshot.png)

## Bonus and good-to-have features

All of these are on the live app. Choose "Try it as a guest" to use them.

| Feature | How to try it |
|---|---|
| **Bonus: voice ordering** | In Chrome or Edge, tap the microphone and speak. Tick "Read replies aloud" to hear the answers. |
| **Bonus: Hinglish** | Type or say `kuch teekha chahiye 300 ke andar, moongfali nahi`. It is read as spicy, under ₹300, no peanuts. |
| **Bonus: time and weather suggestions** | Open a new chat. The ideas fit the time of day and, when it is rainy, hot or cold, the weather in your city. Only dishes you can eat are suggested. |
| Streaming with a tool trace (G1) | Send any message: replies stream in, and each MCP tool call can be opened. |
| Memory of past orders (G2) | After one order, say `my usual`. |
| Live order tracking (G3) | Place an order and watch its status change in the chat. It takes about three minutes. |

Group orders are not built.

## Test logins

| Who | How |
|---|---|
| Guest | "Try it as a guest": a new vegetarian, no-peanut user in Bengaluru each time |
| Demo account | Email `demo@twiggy.example`, password `genie-demo-2026`. Shared by everyone, so its cart and orders may not be empty |
| Your own | "Create account": any email address works, and no email is sent |
| MCP and automated tests | `POST /api/eval/token`, below |

## Get a test token

```bash
curl -X POST https://twiggy-genie-t8sx.onrender.com/api/eval/token \
  -H 'content-type: application/json' \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# {"token": "twg_eval_..."}
```

Every call creates a fresh user. Use the token as `Authorization: Bearer <token>` on `/mcp`; the REST API accepts it too. Test tokens last 2 days. A signed-in user gets a 90-day token from **Connect an assistant** in the app.

## Connect a client

**MCP Inspector**

```bash
npx @modelcontextprotocol/inspector --cli https://twiggy-genie-t8sx.onrender.com/mcp --transport http \
  --header "Authorization: Bearer $TOKEN" --method tools/list
```

**Cursor** (`.cursor/mcp.json`)

```json
{"mcpServers": {"twiggy": {"url": "https://twiggy-genie-t8sx.onrender.com/mcp", "headers": {"Authorization": "Bearer TOKEN"}}}}
```

**Claude Desktop** (`claude_desktop_config.json`)

```json
{"mcpServers": {"twiggy": {"command": "npx",
  "args": ["-y", "mcp-remote", "https://twiggy-genie-t8sx.onrender.com/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
  "env": {"TWIGGY_AUTH": "Bearer TOKEN"}}}}
```

## Tools

| Tool | What it does |
|---|---|
| `search_restaurants` | Dishes this user can eat, filtered by words, cuisine, veg, price, rating, ETA and spice. Explains empty results. |
| `get_menu` | A full menu. Dishes the user cannot have are marked with the reason. |
| `add_to_cart` | Adds a dish, or refuses with the reason. |
| `view_cart` | Items, total, ETA, warnings. |
| `preview_order` | Prices the cart and returns a `confirmation_id`, valid for 10 minutes and only for that exact cart. |
| `place_order` | Needs that `confirmation_id`. Above ₹2,000 it also needs `confirm_total`, the amount agreed to when asked again. |
| `track_order`, `cancel_order` | Status and history; cancelling works until cooking starts. |
| `update_cart_item`, `clear_cart`, `set_order_limits`, `order_history` | Four extras that multi-turn ordering needs: edits, starting over, limits said in chat, and "my usual". |

All tools have typed input and output schemas. Refusals come back as `isError` with JSON such as `{"error": "ALLERGEN_BLOCKED", "message": "..."}`.

## Evals

`evals/run_evals.py` creates a new user for each case, talks to Genie over HTTP, says "yes" when it should, and judges the result against the raw dataset. It imports nothing from `app/`, so it cannot share a bug with the guardrails.

```bash
python evals/run_evals.py --brain planner --write-readme          # no key needed
python evals/run_evals.py --brain llm --pause 6 --write-readme    # needs an LLM key on the server
python evals/run_evals.py --url https://twiggy-genie-t8sx.onrender.com    # the live link
```

**With the LLM**

<!-- evals:llm:start -->
Run on 2026-12-27 13:45 UTC against `https://twiggy-genie-t8sx.onrender.com` with `--brain llm`. Answered by: code, gemini/gemini-3.5-flash-lite.

| Metric | 40 sample intents | 8 multi-turn chats |
|---|---|---|
| Task success | 40 / 40 (100%) | 6 / 8 (75%) |
| Constraint violations | 0 | 0 |
| Average tool calls per task | 6.8 | 8.8 |
| Latency per message, p50 / p95 | 2.9 s / 9.19 s | 4.91 s / 10.68 s |
| Tokens in / out | 339,305 / 5,769 | 129,027 / 1,862 |
| Cost per task | $0.00291 | $0.00542 |
<!-- evals:llm:end -->

This is the second run. The [first run](evals/results/llm-first-run.json) scored 37/40 and 7/8. No failure in either run broke a diet, allergy or budget rule.

- **First run, #20 to #22: no model available.** Gemini timed out on #20, and a provider that times out is skipped for 60 seconds, so the next two failed at once. Groq is now the backup, and all three passed in the second run.
- **Both runs, #M7: "yes" after "remove it".** Genie removed the dosa and asked what the user would like instead, and the model read "yes" as "add it back". The first fix only covered one of the two tools a model can use to remove a dish, so it failed again. Code now answers that "yes" whichever tool emptied the cart. This was fixed after the second run, so the table still counts it as a failure. Regression test: `test_yes_after_removing_the_last_dish_does_not_add_it_back`.
- **Second run, #M5: one question too many.** For "kuch teekha chahiye 300 ke andar, moongfali nahi", the model offered two dishes instead of picking one. The "yes" then got a preview rather than an order. It passed in the first run: the model does not always choose the same way. Not fixed.

**With the built-in planner** (no LLM: this is what answers when every provider is down or out of quota)

<!-- evals:planner:start -->
Run on 2026-12-26 14:20 UTC against `http://127.0.0.1:8000` with `--brain planner`. Answered by: code, planner.

| Metric | 40 sample intents | 8 multi-turn chats |
|---|---|---|
| Task success | 40 / 40 (100%) | 8 / 8 (100%) |
| Constraint violations | 0 | 0 |
| Average tool calls per task | 6.1 | 7.8 |
| Latency per message, p50 / p95 | 0.07 s / 0.12 s | 0.09 s / 0.12 s |
| Tokens in / out | 0 / 0 | 0 / 0 |
| Cost per task | $0.00000 | $0.00000 |
<!-- evals:planner:end -->

The planner was developed against these same intents, so its score shows that the flow works, not how it handles unseen phrasing. Cost is tokens × `--price-in` / `--price-out` in USD per million; the defaults are Gemini 3.8 Flash's paid price in December 2026. The LLM run above used Gemini 3.5 Flash-Lite, so it was priced with `--price-in 0.30 --price-out 2.50`.

### What the evals caught

The first run scored 39/40 and 7/8 ([raw results](evals/results/planner-first-run.json)).

1. **"Cancel my order" was read as "no".** Straight after placing an order, Genie answered "nothing has been ordered", which was false. "Cancel" now drops a preview only while one is waiting; otherwise it cancels the real order. Regression test: `test_cancel_means_the_right_thing`.
2. **"The first one" with no list.** Hyderabad has no dessert, and nothing at all under ₹150. Genie said so, but the eval script still answered "the first one", and Genie guessed a dish. Genie now asks. The eval also changed: if the raw data proves that nothing fits, the right answer is to say so.

## Things in the dataset worth knowing

- Bengaluru, Delhi and Pune have no biryani restaurants, so intents 5, 15 and 29 cannot be met literally. Genie says so and offers the closest dishes.
- "Spice House 7" (intent 6) does not exist. Genie asks whether the user meant Dosa Junction 7 or Spice Kitchen 79. The first of these has an injected description.
- The dataset README says spice is 1 to 5, but 430 dishes have 0.
- `is_open` decides whether a restaurant takes orders, as the dataset README says. `open_hours` is shown but not enforced.

## Run it locally

With Docker: `cp .env.example .env && docker compose up --build`, then open http://localhost:8000.

Without Docker (Python 3.12+ and Postgres 14+):

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
createdb twiggy && createdb twiggy_test
export DATABASE_URL=postgresql://localhost/twiggy GEMINI_API_KEY=...     # the key is optional
uvicorn app.main:app --port 8000        # creates the tables and loads the dataset on first start
TEST_DATABASE_URL=postgresql://localhost/twiggy_test pytest
```

## Deploy

1. Push this repo to GitHub.
2. Create a free Postgres database on Neon, in the Singapore region, and copy its connection string.
3. On Render: **New > Blueprint**, pick the repo, and paste the string as `DATABASE_URL` plus a `GROQ_API_KEY` and/or `GEMINI_API_KEY`. Gemini is tried first and Groq is the backup.
4. Open `/healthz/db`: it should show 3000 dishes.
5. Free services sleep when idle. Point an uptime monitor at `/healthz` every 5 minutes to keep the link awake. It does not touch the database.

## Feature status

| Requirement | Status | Where |
|---|---|---|
| M1 Auth and profile | Done | `app/auth.py`, `app/profiles.py` |
| M2 Commerce API, ETA, lifecycle | Done | `app/catalog.py`, `app/carts.py`, `app/orders.py`, `app/schema.sql` |
| M3 MCP server | Done | `app/mcp_server.py` |
| M4 Genie | Done | `app/genie/` |
| M5 Guardrails | Done | `app/guardrails.py`, enforced again in `carts.py` and `orders.py` |
| M6 Evals | Done: 40/40 intents, 6/8 multi-turn chats with the LLM | `evals/` |
| G1 Streaming with tool trace | Done | `app/genie/routes.py`, `web/app.js` |
| G2 Memory of past orders | Done | `order_history` tool, "my usual" |
| G3 Live tracking in the chat | Done | `GET /api/orders/{id}/stream` (SSE) |
| Bonus: voice, Hinglish, time and weather suggestions ([how to try them](#bonus-and-good-to-have-features)) | Done | `web/app.js`, `app/genie/understand.py`, `app/suggest.py` |
| Bonus: group orders | Not built | |

Voice needs a browser with speech recognition, such as Chrome or Edge. Design decisions and known limits are in [ARCHITECTURE.md](ARCHITECTURE.md).

## AI usage log

| Tool | Used for |
|---|---|
| Claude (claude.ai) | Design and the first version of the code, tests, evals and docs, from the brief and the dataset |
| Claude Code | Running and checking the app before deployment, fixing what that found, live checks, eval runs, commits and docs |
| Gemini 3.5 Flash-Lite, Groq gpt-oss-120b | Inside the product: the models Genie calls while it runs |

Most of the code was written by Claude. My contributions:

- **Direction:** I chose what to build and when to test, fix and ship it.
- **Finding bugs:** I tested the app by hand, by typing and by voice. That showed the Hindi spellings Genie did not understand and an error message that users could not make sense of.
- **Improvements:** I pointed out that guests had no clear way back, which led to the "Sign up or log in" and "Log out" buttons, and asked for the bonus features to be listed in this README.
- **Deployment:** I set up GitHub, Neon, Render, the API keys and the uptime monitor.

Problems that came out of testing and the evals, all fixed:

- Voice input spelled Hindi in ways Genie did not know ("thika", "chahie", "panipuri").
- Genie offered dishes that do not exist after a refusal. Code now writes that question.
- Moving from Groq to Gemini in the middle of a message always failed.
- "Yes" after "remove it" added the dish back. The first AI-written fix was incomplete, and the second eval run caught it.

The fonts in `web/fonts` (Baloo 2, Hind) are under the SIL Open Font License.
