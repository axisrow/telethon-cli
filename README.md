# telethon-cli

`telethon-cli` is a separate installable package that exposes:

- a stable command tree for the public `TelegramClient` API;
- a generic dispatcher for internal `telethon` and `telethon_generator` callables;
- env-first client configuration through `TELETHON_API_ID` and `TELETHON_API_HASH`,
  with optional session overrides.

## Installation

Install the package in editable mode:

```bash
python -m pip install -e .
```

Set the required Telethon credentials before running commands. You can export
them directly in the shell:

```bash
export TELETHON_API_ID=...
export TELETHON_API_HASH=...
```

You can also keep them in a `.env` file in the current working directory or at
the project root:

```dotenv
TELETHON_API_ID=...
TELETHON_API_HASH=...
```

On first login, `telethon-cli` can create and store a Telethon session in the
project automatically. You can create it explicitly:

```bash
telethon-cli login
```

Typical first-run flow:

```bash
python -m pip install -e .
telethon-cli login
telethon-cli users get-me --output json
```

To remove the saved session and force a fresh login next time:

```bash
telethon-cli logout
```

Or just run the first command in an interactive terminal and let the CLI ask for
your phone number, login code, and Telegram 2FA password when needed:

```bash
telethon-cli users get-me --output json
```

By default the session is stored in `.telethon-cli/session` under the project
root. You can override it explicitly:

```bash
telethon-cli users get-me --session /path/to/session --output json
telethon-cli users get-me --env-file /path/to/telethon.env --output json
```

`telethon-cli` reads the current process environment and also loads `.env`
automatically when present. If the same Telethon setting is defined both in the
environment and in `.env`, and the values differ, the command exits with an
error instead of silently choosing one. CLI flags such as `--api-id`,
`--api-hash`, `--session`, and `--2fa-password` still override both.

In non-interactive environments, automatic login is not possible. In that case,
create the session in advance with `telethon-cli login` and reuse it later.

Smoke-test the installation:

```bash
python -m telethon_cli registry public --output json
telethon-cli users get-me --output json
```

Dangerous features are gated behind project-wide developer mode. Enable it once
from settings and explicitly confirm the warning before using `call`,
`registry project`, `$ref`, or `$call` payload helpers:

```bash
telethon-cli settings developer-mode --enable --accept-dangerous-features
```

Examples:

```bash
telethon-cli users get-me --output json
telethon-cli messages send-message --entity me --message "hello"
telethon-cli call telethon.utils.parse_phone --args-json '["+1 234 567"]'
telethon-cli call telethon.tl.functions.help.GetConfigRequest --client-invoke --output json
telethon-cli settings show --output json
```
