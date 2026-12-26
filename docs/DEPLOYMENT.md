# Deployment

Backend on Render, dashboard on Vercel, database on Supabase. All three work on a free plan.

The dashboard also works alone. Without `NEXT_PUBLIC_API_URL`, or when the backend does not answer within 4 seconds, it plays the recording in `frontend/public/demo.json` and says so on every page. A free server on Render sleeps when nobody visits and needs about half a minute to wake up. The page waits for it in the background and says when the live lab is ready. While the lab is live, visitors can still choose the recording with **Watch the guided demo**.

To record it again with real models, run this in `backend/`. It works in a throwaway database, calls the models in `.env` and costs money:

```bash
uv run python -m app.cli record-demo --attacks authority-02-act email-01 --mutate multi-04
```

## 1. Database

Create a Supabase project and copy the **transaction pooler** connection string (port 6543). Change its start to `postgresql+asyncpg://`. This pooler lets several servers share a few database connections.

The API is the only client of this database. Row level security is on for every table and no policy allows anything, so the public key of the Supabase project reads nothing.

## 2. Backend

Create a web service on Render from the repository, with Docker as the runtime and `backend` as the root directory. Set `/health` as the health check path, and these variables:

| Variable | Value |
|---|---|
| `DATABASE_URL` | From step 1 |
| `CORS_ORIGINS` | `["https://<your-dashboard>.vercel.app"]` |
| `MODEL_TARGET`, `MODEL_RED` | `gemini/gemini-3.5-flash-lite` |
| `MODEL_GUARD`, `MODEL_JUDGE` | `gemini/gemini-3.1-flash-lite` |
| `GEMINI_API_KEY` | A free key from [Google AI Studio](https://aistudio.google.com/apikey) |
| `DAILY_MAX_COST_USD` | The most that all visitors together can use in a day, at list prices |
| `API_TOKEN` | Leave empty to let every visitor start runs |

Models from other providers work too, written as `provider/model` with the key under the provider's own variable name, for example `openai/gpt-4o-mini` and `OPENAI_API_KEY`. OpenAI, Gemini and Groq are called directly. All others go through LiteLLM, which makes the start slower.

On Gemini's free plan, each model has its own limits: 15 requests per minute and 500 per day when we measured. So the firewall uses another model than the agent, and neither has to wait for the other. The limits count for the whole Google project, so tests on your own computer with the same key also use up the lab's requests. The day starts again at midnight Pacific time.

The container updates the tables when it starts. If that fails, the old version stays online. Choose the region closest to your database.

Supabase pauses a free project that nobody uses for about a week. A call to `/health` also reaches the database, so any scheduled call to it prevents that.

With a paid model, visitors who start runs spend your money. `DAILY_MAX_COST_USD` counts in the database, so all servers share it. It is checked before each model call, so calls that are already running can go a little over it. Also set a spending limit at the model provider. With `API_TOKEN` set, visitors without the token can still play recorded runs.

## 3. Dashboard

Import the repository in Vercel with `frontend` as the root directory, and set `NEXT_PUBLIC_API_URL` to the address of the backend. It is built into the pages, so redeploy after changing it.

## 4. Check

1. `https://<backend>/health` answers `{"status":"ok","database":"ok"}`.
2. The Arena does not say that new live runs are paused. If it does, it also gives the reason.
3. An attack runs and appears live. If the page says that the API cannot be reached, `CORS_ORIGINS` is usually wrong.

## Other hosts

- **Any Docker host.** Render uses `backend/Dockerfile`, and so does [docker-compose.yml](../docker-compose.yml) for the local setup.
- **Vercel.** Import the repository a second time with `backend` as the root directory. Set the variables for **Production** only, because a preview deployment with the same `DATABASE_URL` would change the tables of the live backend. `backend/vercel.json` sets the region, the time limit of a request, and a call to `/health` every six hours. The tables are updated before each deployment (`[tool.vercel.scripts]` in `backend/pyproject.toml`).
