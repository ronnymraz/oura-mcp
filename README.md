<img src="assets/icon.svg" width="64" height="64" alt="">

# oura-mcp

A small, independent, read-only [Oura API v2](https://cloud.ouraring.com/v2/docs)
server for local MCP clients. Get last night's sleep, today's readiness and
personal recovery baselines in one call, or query individual metrics as JSON.

> [!IMPORTANT]
> **Check the terms before connecting a client.** Sections 1 and 4(d) of the
> [Oura API and MCP Agreement](https://cloud.ouraring.com/legal/api-agreement)
> reserve LLM access to Oura's own MCP server and prohibit supplying API data to
> AI models or platforms. This project calls the REST API directly. Keep live
> data out of AI clients unless you have separate authorization from Oura.
> The test suite uses synthetic data and needs no Oura account.

## Install

Use macOS or Linux with Python 3.11+ and [uv](https://docs.astral.sh/uv/).
The two direct runtime dependencies are the official `mcp` SDK and `httpx2`,
the HTTP client the SDK already uses.

```sh
git clone https://github.com/ronnymraz/oura-mcp.git
cd oura-mcp
uv sync --locked
```

## Authorize once

1. Sign in to [Oura applications](https://cloud.ouraring.com/oauth/applications)
   and create a personal OAuth application. Set the redirect URI to exactly
   `http://localhost:8765/callback`. Save the app and locate its client ID and secret.
2. Set the environment on the machine that will run the server. These Bash and
   Zsh prompts keep values out of shell history. The secret prompt hides input.

   ```sh
   printf 'Oura client ID: '
   read -r OURA_CLIENT_ID
   printf 'Oura client secret: '
   read -rs OURA_CLIENT_SECRET
   printf '\n'
   export OURA_CLIENT_ID OURA_CLIENT_SECRET
   ```

3. Run `uv run --locked oura-mcp auth`. Open the printed URL, approve the
   requested scopes and check the terminal for confirmation. For a different
   port, register the matching URI and use `auth --port 9123`.

**Remote shell or separate browser** - Run `uv run --locked oura-mcp auth --headless`
on the server. Open the URL on your own device. The localhost page may fail to
load, which is expected. Copy the full redirected URL from the address bar
into the hidden terminal prompt. If you paste just the code, also paste the
returned `state` when prompted. No listener or port forwarding is needed.
Keep the URL, code and state private.

| Environment variable | Purpose |
| --- | --- |
| `OURA_CLIENT_ID` | Required Oura app ID for authorization and refresh |
| `OURA_CLIENT_SECRET` | Required Oura app secret for authorization and refresh |
| `OURA_TOKEN_FILE` | Optional path, default `~/.config/oura-mcp/tokens.json`. Use the same path for auth and serve. |

## Run over stdio

```sh
uv run --locked oura-mcp serve
```

The process waits for MCP messages on stdin. Running `oura-mcp` without a
subcommand does the same thing. Normally your client starts it. For a local
non-AI MCP client that supports `${env:NAME}` substitution, use this example
with the absolute path to the checkout.

```json
{
  "mcpServers": {
    "oura": {
      "command": "/absolute/path/to/oura-mcp/.venv/bin/oura-mcp",
      "args": ["serve"],
      "env": {
        "OURA_CLIENT_ID": "${env:OURA_CLIENT_ID}",
        "OURA_CLIENT_SECRET": "${env:OURA_CLIENT_SECRET}"
      }
    }
  }
}
```

Variable expansion depends on the client. If yours lacks it, use its secret
manager or pass through the environment from the launching process. Set
`OURA_TOKEN_FILE` there too if you customized the path. Never put credentials
in the checkout, the command line or a shared client config.

## Tools

Date ranges use inclusive `start_date` and `end_date` in `YYYY-MM-DD` format.
The default is seven days ending today. Setting only `end_date` shifts that
window. Today follows the server's local calendar, so specify dates explicitly
on a host in another timezone. All collections follow `next_token` to the end.

| Tool | Result |
| --- | --- |
| `recovery_snapshot` | Optional `day`. Main sleep, daily sleep score, readiness and 7-day and 30-day baselines |
| `personal_info` | Age, height, weight and biological sex. No arguments, email or user ID |
| `sleep_periods` | Bedtimes, stage durations, latency, efficiency, mean and lowest HR, HRV, breathing rate and 5-minute hypnogram |
| `daily_sleep` | Sleep score and contributors |
| `daily_readiness` | Score, contributors, temperature deviation and trend in °C |
| `daily_activity` | Score, steps, calories, walking equivalent and minutes by intensity |
| `heart_rate` | ISO 8601 `start_datetime` and `end_datetime` with offsets, default last 24 hours |
| `workouts` | Activity, start and end times, intensity, source, distance and calories |
| `sessions` | Type, times, mood and averages of available HR and HRV samples |
| `daily_spo2` | Mean oxygen saturation and breathing disturbance index |
| `daily_stress` | High stress and recovery minutes and day summary |
| `daily_resilience` | Resilience level and contributors |
| `vo2_max` | VO2 max estimates when available |
| `cardiovascular_age` | Vascular age and pulse wave velocity when available |

- **Recovery** uses the longest `long_sleep` for each Oura day. Each baseline
  averages the preceding 7 or 30 calendar days, excluding the target day and
  naps. HRV (ms), lowest sleeping HR (bpm) and sleep duration (minutes) each
  have their own `mean` and sample count `n`. Missing values are skipped.
  Unsynced sleep or readiness returns `null`. Open the Oura app to sync.
- **Heart rate** returns up to `max_points` samples (default 144, range 1-500).
  Larger results use equal time intervals with minimum, mean, maximum and
  count. Empty intervals are omitted.
- **Sleep** durations are in minutes. Each character of `hypnogram_5_min`
  represents deep sleep (`1`), light sleep (`2`), REM (`3`) or awake (`4`).

## Security and troubleshooting

- MCP uses stdio only. Only interactive `auth` binds a socket, on IPv4
  loopback for up to five minutes. Both flows validate state and use
  [OAuth authorization code with PKCE](https://cloud.ouraring.com/docs/authentication).
- Oura data access is limited to GET requests under `/v2/usercollection/`.
  The only POST is to `/oauth/token` for sign-in and refresh. There is no
  arbitrary URL tool, write tool, persistent health data cache or telemetry export.
- The [v2 scope list](https://cloud.ouraring.com/v2/static/json/openapi-1.44.json)
  gives us `personal daily heartrate workout session spo2 heart_health stress`.
  Oura's official docs don't list `stress` but the live API requires it for
  `daily_stress` and `daily_resilience`. Email and tags are excluded.
- The token file is plaintext, owner-only (`0600`). Keep it in a private
  directory outside the repo. A sibling lock serializes refreshes across
  processes. Rotated tokens replace the file atomically. The client secret
  stays in the environment and is never stored in the file.
- Missing or revoked tokens require another `auth`. For a 403, check Oura
  membership and granted scopes. For a 429, the process reports the wait and
  blocks new requests until `Retry-After` elapses (60 seconds if absent).
  Treat tool output as sensitive health data and check client logging settings.

## Development

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest -q
```

The tests mock Oura HTTP, run a real loopback callback and launch the installed
stdio command. [MIT license](LICENSE) covers this project's code.
