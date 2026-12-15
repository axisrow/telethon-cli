# telethon-cli

`telethon-cli` is a separate installable package that exposes:

- a stable command tree for the public `TelegramClient` API;
- a generic dispatcher for internal `telethon` and `telethon_generator` callables;
- env-first client configuration through `TG_API_ID` and `TG_API_HASH`,
  with optional session overrides.

## Installation

Install from PyPI:

```bash
python -m pip install telethon-cli
```

For local development, install the package in editable mode:

```bash
python -m pip install -e '.[floodgate]'
```

Set the required Telethon credentials before running commands. You can export
them directly in the shell:

```bash
export TG_API_ID=...
export TG_API_HASH=...
```

You can also keep them in a `.env` file in the current working directory or at
the project root:

```dotenv
TG_API_ID=...
TG_API_HASH=...
```

Legacy `TELETHON_API_ID`, `TELETHON_API_HASH`, `TELETHON_SESSION`, and
`TELETHON_PASSWORD` are still accepted as compatibility aliases. When both
namespaces are present, `telethon-cli` requires the values to match.

### User config

Settings that should persist across projects can live in an optional
user-level config file at `~/.config/telethon-cli/config.json` (override the
base directory with `XDG_CONFIG_HOME`):

```json
{
  "api_id": 12345,
  "api_hash": "...",
  "session": "/path/to/session",
  "proxy": "socks5://user:pass@host:1080"
}
```

A missing file is not an error. Unknown keys are rejected so typos never pass
silently, and secrets such as `api_hash` belong here or in the environment —
never in committed files. Inspect the effective configuration, including where
every value came from, with `telethon-cli config show`.

### Proxy

On networks where Telegram is throttled or blocked, route the client through a
proxy with `TG_PROXY` (or the `--proxy` flag, or legacy `TELETHON_PROXY`):

```dotenv
TG_PROXY=socks5://user:pass@host:1080
```

Supported schemes: `socks5`, `socks4`, `http`. DNS resolves on the proxy side
(`rdns=True`), which is what censored networks usually need. The proxy is used
by every command that connects.

The proxy support needs one extra dependency:

```bash
python -m pip install 'telethon-cli[proxy]'
```

Without it the CLI exits with an error instead of silently ignoring the proxy.

### Client settings

The rest of the `TelegramClient` constructor is configured the same way as
the proxy: a flag on every command, a `TG_*` variable, or a key of the user
config.

| Setting | Flag | Variable | Value |
|---|---|---|---|
| Device model | `--device-model` | `TG_DEVICE_MODEL` | text |
| System version | `--system-version` | `TG_SYSTEM_VERSION` | text |
| App version | `--app-version` | `TG_APP_VERSION` | text |
| Language code | `--lang-code` | `TG_LANG_CODE` | text, e.g. `en` |
| System language code | `--system-lang-code` | `TG_SYSTEM_LANG_CODE` | text, e.g. `en` |
| Request timeout | `--timeout` | `TG_TIMEOUT` | seconds |
| Request retries | `--request-retries` | `TG_REQUEST_RETRIES` | integer |
| Connection retries | `--connection-retries` | `TG_CONNECTION_RETRIES` | integer |
| Retry delay | `--retry-delay` | `TG_RETRY_DELAY` | seconds |
| Auto reconnect | `--auto-reconnect` | `TG_AUTO_RECONNECT` | `true` or `false` |
| Flood sleep threshold | `--flood-sleep-threshold` | `TG_FLOOD_SLEEP_THRESHOLD` | seconds |

A setting that is given nowhere is not passed to Telethon, so Telethon's own
default applies. `telethon-cli config show` lists every setting with its source.

The write commands (`forums create`, `forums create-topic`, `chats add-member`,
`chats export-invite`) ignore `--request-retries`, `--auto-reconnect` and
`--flood-sleep-threshold`: nothing they send is ever retried, whatever the
settings say.

`--timeout` is also a parameter of `dialogs conversation`. There the flag
belongs to the method, and the connection timeout comes from `TG_TIMEOUT`.

The other constructor parameters and the public properties are deliberately
not exposed. Each reason is recorded in `CONSTRUCTOR_PARAM_STATUS`
(`src/telethon_cli/config.py`) and `PROPERTY_STATUS`
(`src/telethon_cli/registry.py`); the coverage contract test holds both
tables to the Telethon signature, so a parameter added upstream is red until
it gets a status.

### Floodgate

Every command that talks to Telegram sends through the shared Floodgate
([`telethon-floodgate`](https://github.com/axisrow/telethon-floodgate)): the
client gets it before it connects, so the connection's own first requests are
paced like every other one. When the gate asks for a wait, the command sleeps
it out (up to a minute, reported on stderr) and then continues; a longer wait
is refused with the time to retry and exit code `2`, and nothing is sent.

The gate lives in memory, so its budgets apply within one command; the next
command starts with empty windows.

The protection needs one extra dependency:

```bash
python -m pip install 'telethon-cli[floodgate]'
```

Without it no request is sent: every command that would contact Telegram exits
with an error saying so.

On first login, `telethon-cli` can create and store a Telethon session in the
project automatically. You can create it explicitly:

```bash
telethon-cli login
```

To sign in as a bot, give its token instead of a phone number:

```bash
telethon-cli login --bot-token 123456:ABC-DEF...
```

The `auth` commands sign in by themselves, as the Telethon methods do: they run
on a client that is connected but not logged in yet. So `auth start`,
`auth sign-in --phone … --code …` and `auth send-code-request --phone …` work
on a fresh session, and `auth sign-in --bot-token …` signs one in as a bot.
`auth qr-login` prints a login link on stderr and waits until it is opened; if
the link expires first, the command exits with `2`.

Typical first-run flow:

```bash
python -m pip install -e '.[floodgate]'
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
automatically when present. The user config file participates in the same
chain: CLI flags > environment/`.env` > user config > defaults. If the same
Telethon setting is defined in several sources with different values, the
command exits with an error instead of silently choosing one. CLI flags such
as `--api-id`, `--api-hash`, `--session`, and `--2fa-password` still override
everything.

In non-interactive environments, automatic login is not possible. In that case,
create the session in advance with `telethon-cli login` and reuse it later.

Smoke-test the installation:

```bash
telethon-cli --help
python -m telethon_cli registry public --output json
telethon-cli users get-me --output json
```

## Flag values

Every command has one flag per parameter of its Telethon method, and the value
of a flag is read as the parameter's type says:

- **Text stays text**, whatever it looks like: `--message 12345` sends the
  text `12345`, `--message null` the word `null`, and `--message '{"a":1}'`
  that exact text, not an object. A file flag is read as text too, so
  `uploads send-file --file 12345` is the path `12345`, not a number. To pass
  text with escapes, quote it as JSON: `--message '"line 1\nline 2"'`.
- **Numbers are checked**: `--limit 10`, `--wait-time 0.5`. A value that is not
  a number is refused with exit code `2` (`--limit must be a number, not
  'abc'`), and an integer parameter takes an integer only. A count is whole
  however Telethon annotates it: `--limit 1.5`, `NaN` and `Infinity` are
  refused, because the request cannot carry them.
- **A list is a list**: `auth qr-login --ignored-ids '[7]'` takes a list of
  integers and `--ignored-ids 7` is refused. Where a method takes either,
  both are read (`messages get-messages --ids 5` and `--ids '[5, 6]'`).
- **Booleans are `true` or `false`** (also `1` or `0`, in any case):
  `--link-preview false`. Anything else is refused. The one parameter
  Telethon does not annotate is read as a boolean too: `updates
  set-receive-updates --receive-updates False` turns them off, like `false`.
- **`null` means something or is refused.** A text parameter keeps the word
  (`--message null`, a file named `null`) unless its type is optional
  (`--parse-mode null` is no parse mode). A parameter that takes no text
  reads it as "not set" where Telethon's default is `None`: `--limit null` on
  `get-messages` and `iter-messages` asks for the whole history,
  `--code-callback null` is no callback. Anywhere else it is refused with
  exit code `2`.

`messages get-messages` reads one message unless you ask for more — the same
default as `client.get_messages(chat)` in Python, which the flag call no
longer loses: `--entity me` without `--limit` means `--limit 1`, for the flags
and for `--args-json`/`--kwargs-json` alike. A `--min-id` + `--max-id` pair
keeps Telethon's range reading, `--ids` works as before, and `iter-messages`
without `--limit` still pages through everything.

A parameter whose type does not settle the reading keeps the older one: the
value is JSON when it is valid JSON, otherwise the text itself. That is the
case for entities, message references, filters, buttons and other objects, and
for text next to a number (`EntityLike`: a number is an id, text is a name), so
`--entity -1001234567890` is a number and `--entity @channel` a name. A list
still parses where the parameter takes one — `--file '["a.jpg", "b.jpg"]'`
sends an album and `--caption '["one", "two"]'` names both captions — and its
items are read like single values, so a path inside a list stays a path.
Telethon's own composite annotations are read as declared, so a single
`send-file --file` value is always text. It is also the older case where
Telethon leaves an annotation unevaluated, and for the curated write commands,
whose text parameters are always taken as written. A `$ref` or `$call` stays
an explicit object in every reading.

Some objects can be given without developer mode:

- `--buttons` takes JSON rows. A string is a text button; an object is one of
  Telethon's button constructors, named by `type`, with its arguments. A
  normal keyboard and an inline one cannot be mixed: the CLI refuses it with
  Telethon's own reason and exit code `2`, before a client exists.

  ```bash
  telethon-cli messages send-message --entity me --message "Choose" --buttons '[["OK", "Cancel"]]'
  telethon-cli messages send-message --entity me --message "Open" --buttons '[{"type": "url", "text": "Site", "url": "https://example.org"}]'
  ```

  A whole keyboard is `{"type": "clear"}` or `{"type": "force_reply", ...}`
  (Telethon's `Button.clear()` and `Button.force_reply()`), and `null` is no
  keyboard. What Telethon would drop without a word and send as an empty
  keyboard — an empty object, an empty row, a class instead of a button — is
  refused with exit code `2` before a client exists. `buttons
  build-reply-markup` builds the keyboard and nothing else: it needs no
  credentials, no session and no connection.
- `--filter` takes the name of a filter class of the family the method takes:
  18 message filters (`InputMessagesFilterPhotoVideo`, ...) for `messages
  get-messages` and `iter-messages`, and 8 participants filters
  (`ChannelParticipantsAdmins`, ...) for `chats get-participants` and
  `iter-participants`. A filter of the other family is refused with exit code
  `2` and the list for that method, whether it is named or brought as a
  `$call` object.
- `--key` and `--iv` take hex: `00ff`.
- A `$ref` or `$call` under `telethon.tl.types` is always allowed, because
  those are plain constructors:
  `--entity '{"$call": {"path": "telethon.tl.types.PeerUser", "args": [7]}}'`.
  Anywhere else, `$ref` and `$call` still need developer mode.
- A parameter whose value is a Telethon object takes that object as a `$call`
  of `telethon.tl.types`. A raw JSON object, a list of them or an id is
  refused with exit code `2` before a client exists; the refusal and `--help`
  name the family and show a `$call` that reaches the request:

  ```bash
  telethon-cli bots inline-query --bot @like --query "hello" --geo-point '{"$call": {"path": "telethon.tl.types.InputGeoPoint", "kwargs": {"lat": 1, "long": 1}}}'
  ```

  `messages send-message --formatting-entities` takes a list of message
  entities this way (one `$call` each), `--attributes` a list of document
  attributes, and `messages forward-messages --reply-to` an `InputReplyTo`
  object, where `send-message --reply-to` is an integer: `--help` says which
  for each command. For an album `--formatting-entities` also takes one list
  per file; for a single file a list of lists is refused, since the request
  could not carry it.

What a flag cannot carry at all, such as a callback or an event builder, is
refused with a message that says so, and `--help` marks the flag.

`--help` also says what every flag carries: `text`, `an integer`, `a number`,
`true or false`, `a list of integers`, or the family of an object with a
`$call` that works. `--args-json` and `--kwargs-json` keep their JSON values,
but the call they make is held to the same types before a client exists, and
three methods that cannot take an argument the way it is written are handled
by the CLI: see [Checked before a client exists](#checked-before-a-client-exists).

`--args-json` and `--kwargs-json` are not affected: they carry values that are
already JSON.

Dangerous features are gated behind project-wide developer mode. Enable it once
from settings and explicitly confirm the warning before using `call`,
`registry project`, or the `$ref` and `$call` payload helpers anywhere but
under `telethon.tl.types` (see "Flag values"):

```bash
telethon-cli settings developer-mode --enable --accept-dangerous-features
```

`call` never creates a `TelegramClient`: `call telethon.TelegramClient --method …`
and a `$call` of `telethon.TelegramClient` are refused with exit code `2`,
because a client made outside the CLI would have no Floodgate. Use the command
for the method, or send a request with `--client-invoke`.

Examples:

```bash
telethon-cli users get-me --output json
telethon-cli messages send-message --entity me --message "hello"
telethon-cli call telethon.utils.parse_phone --args-json '["+1 234 567"]'
telethon-cli call telethon.tl.functions.help.GetConfigRequest --client-invoke --output json
telethon-cli settings show --output json
telethon-cli config show --output json
```

## Coverage contract

The command tree mirrors the public `TelegramClient` API one to one: every
public method of every Telethon mixin is exactly one command, and every
parameter is exactly one flag. The commands are found by reflection over the
MRO of `telethon.TelegramClient`, so a method or mixin added by a Telethon
upgrade becomes a command as soon as the package is upgraded — no mixin or
method is listed by hand. The only commands without a Telethon method are the
curated chat writes (`chats add-member`, `chats export-invite`), which the
contract test declares by name.

`tests/test_coverage_contract.py` holds the CLI to that. It computes the
Telethon surface on its own and fails on a method without a command, a
parameter without a flag, or a flag collision that was not declared. After
upgrading Telethon, run the suite: a new command is red until it has an entry
in the live-test matrix (`src/telethon_cli/command_matrix.py`).

A daily job (`.github/workflows/coverage.yml`) runs the same test against the
newest Telethon on PyPI and reports drift in an issue, so a release is noticed
without anyone upgrading by hand. It can also be started from the Actions tab.

## Checked before a client exists

Whatever a command was given — flags, `--args-json`, `--kwargs-json` and the
`--args-file`/`--kwargs-file` forms — is held to the types of the method's
parameters before any client exists. A JSON object or list where a number or a
boolean belongs, a fraction of a count, something that is not a callable where
the method asks for one, or a raw value where a Telethon object belongs, is
refused with exit code `2`, the flag is named, and nothing connects:

```bash
telethon-cli messages iter-messages --entity me --kwargs-json '{"limit": 1.5}'
# exit 2: --limit must be an integer, not 1.5
```

A plain value of another kind is left to Telethon, as before: it takes a
phone number as an integer.

Three of Telethon 1.46.0's methods cannot take an argument the way the flag
reads it. The CLI hands over what the method takes, or refuses; each is held
to the real method by the test suite.

- `dialogs get-dialogs` and `iter-dialogs` call `.timestamp()` on their offset
  date, which a number does not have. `--offset-date` is handed over as the
  date it names: Unix seconds, UTC, from 1901 to 2038. Anything else is
  refused. The other date parameters, such as `--schedule`, are left as
  Telethon documents them.

  ```bash
  telethon-cli dialogs get-dialogs --limit 100 --offset-date 1797220000
  ```

- `messages send-read-acknowledge` reads the id off `message.id`, so an
  integer id, which its documentation admits, failed there. Integer ids now
  name what to read up to: the highest of them. An explicit `--max-id` keeps
  its priority over `--message` (`--max-id null` is none, and the ids are
  read), Message objects are left to Telethon, and an empty or mixed list is
  refused, because an empty one would mark the whole chat as read.

  ```bash
  telethon-cli messages send-read-acknowledge --entity me --message '[3, 10]'
  # reads up to message 10, like --max-id 10
  ```

- `chats edit-admin` in a normal group: the group has only the overall admin
  status, and Telethon derives it from the permission flags and fails on the
  way. Without an explicit `--is-admin` the command stops before the request
  that changes the status, and the message asks for one: `--is-admin true`
  makes the user an admin with every right, `--is-admin false` removes the
  rights. A permission flag next to an explicit `--is-admin` stops there too:
  Telethon would leave the flag out of the request of a normal group and send
  the status alone, which would do the opposite of what was asked
  (`--is-admin false --pin-messages true` would remove the admin status). To
  tell a group from a supergroup the peer has to be resolved first, so a
  client is made there, and that lookup is what can reach Telegram: for a
  username, a phone number, or the id of a user or a channel that the session
  does not know yet, it is a request of its own
  (`contacts.ResolveUsernameRequest` for `--entity mygroup`); the id of a
  basic group resolves without one. It is the only thing that leaves; the
  request that changes the status is not made. A supergroup keeps its rights
  per permission.

  ```bash
  telethon-cli chats edit-admin --entity mygroup --user @user --pin-messages true
  # exit 2 in a normal group; in a supergroup it grants the right
  telethon-cli chats edit-admin --entity mygroup --user @user --is-admin true
  ```

## Forums

Two write commands prepare a private forum for tests without a desktop client.
Both change Telegram, so they refuse to run on the project's default session:
select the account explicitly with `--session` (or `TG_SESSION`) and use the
same account for every step.

```bash
telethon-cli forums create --title "QA forum" --session /path/to/qa-session --output json
telethon-cli forums create-topic --forum -1001234567890 --title "Topic A" --session /path/to/qa-session --output json
```

```json
{"chat_id": -1001234567890, "title": "QA forum"}
{"chat_id": -1001234567890, "title": "Topic A", "topic_id": 5}
```

- `forums create` sends one `channels.createChannel` for a supergroup with
  topics enabled. It never sets a public username, invites anyone, or edits an
  existing chat.
- `forums create-topic` adds one topic to the forum given by `--forum`. A
  target that is not a forum is refused; the command never changes chat
  settings.
- `chat_id` is the marked chat id, the same integer other commands accept as
  `--entity`. `topic_id` is the id of the topic's service message and works as
  `--reply-to`:

  ```bash
  telethon-cli messages iter-messages --entity -1001234567890 --reply-to 5 --limit 1
  ```

Each write is sent exactly once and nothing is retried automatically, not
even by telethon's own reconnect: a connection lost after the request went
out is reported as uncertain, and one lost before it is an ordinary error to
run again. The exit code tells a script what happened:

| Exit code | Meaning |
|---|---|
| `0` | Created; the ids are on stdout. |
| `2` | Nothing was written: invalid arguments, no explicitly selected account, the connection was lost before the request went out, or Telegram rejected the request (the message says why). |
| `3` | Uncertain: the request was sent, but Telegram did not confirm it, so the forum or topic may already exist. Check before running the command again. |

## Chat membership

Two write commands of the `chats` group do what no client method does:
telethon has none to add a member or to export an invite link. `registry
public` lists them beside the reflected `chats` commands. Like the forum
commands they refuse the project's default session, so select the account
with `--session` (or `TG_SESSION`):

```bash
telethon-cli chats add-member --entity -1001234567890 --user 123456789 --session /path/to/qa-session --output json
telethon-cli chats export-invite --entity -1001234567890 --title "QA" --usage-limit 1 --session /path/to/qa-session --output json
```

The second command answers with the exported link (abridged):

```json
{"_": "ChatInviteExported", "link": "https://t.me/+…", "title": "QA", "usage_limit": 1, "usage": 0}
```

- `chats add-member` adds one user (`--user`: an id, a `@username` or `me`)
  to the chat `--entity` names. A basic group gets `messages.addChatUser`, a
  supergroup or a channel `channels.inviteToChannel`; any other target is
  refused and nothing is sent. The output is Telegram's answer, and
  `fwd_limit` is `0`: no history of a basic group is forwarded to the
  newcomer.
- `chats export-invite` exports a new invite link of the chat `--entity`
  names (`messages.exportChatInvite`). `--title` names the link,
  `--expire-date` is the Unix time it stops working at, `--usage-limit` how
  many accounts can join with it. Without them the link never expires and has
  no limit. Every run creates a new link; the command does not read the links
  a chat already has.
- An account without the right to add members or to export links gets
  Telegram's refusal and exit code `2`. Nothing is retried, and the exit
  codes mean what they mean for the forum commands above.

## Known upstream gaps

- `dialogs edit-folder --unpack` does not work with Telethon 1.46.0. Its
  `edit_folder` sends `folders.DeleteFolderRequest`, a request that build
  lacks, so the method would fail after connecting. The CLI refuses the
  command with exit code `2` before a client exists. Unpack the folder from
  another Telegram client; `--entity` with `--folder` is not affected. The
  check is made against the installed Telethon, so it goes away by itself
  with a build that has the request.
- Telethon 1.46.0 accepts some `messages send-message` and `uploads send-file`
  flags but silently leaves them out of the request it sends: with `--file`,
  `send_message` forwards only part of its parameters to `send_file`, whose
  album branch drops options such as `--buttons` and `--ttl` of the
  single-file branch, whose request never receives `--noforwards`,
  `--invert-media`, `--allow-paid-floodskip`, `--schedule-repeat-period`,
  `--allow-paid-stars`, `--suggested-post`, `--quick-reply-shortcut` or
  `--update-stickersets-order`; without a file the text branch drops
  `--invert-media` and `--quick-reply-shortcut`; and `send_file` ignores every
  `**kwargs` key, so a `--kwargs-json` extra changes nothing. The CLI refuses
  such a command with exit code `2` before a client exists and names the
  flags, instead of reporting success for a `--noforwards` (or a paid, or a
  scheduled) option that was never requested. A flag at its default value is
  not refused, and the check is held to the real methods of the installed
  Telethon by the test suite, so a build that forwards the fields stops
  refusing.

## Schema Drift (temporary)

Telethon releases lag the live Telegram TL schema. When a channel's history
contains constructors the installed telethon does not know, iterating it fails
with `TypeNotFoundError`. `telethon-cli schema` is an explicitly **temporary**
bridge for that gap until upstream telethon ships a release covering the live
schema.

Check for drift — bundled layer vs a published schema, optionally with a
read-only live probe of a channel (requires a logged-in session):

```bash
telethon-cli schema status --schema-file path/to/api.tl
telethon-cli schema status --schema-file path/to/api.tl --probe @somechannel
```

`status` is read-only and needs no developer mode. It exits non-zero when the
published layer cannot be determined, or when the probe hits unknown
constructors (their ids are listed).

Where to get a schema text: there is no public auto-updating source — the
PyPI sdist stopped shipping `telethon_generator` data, and the upstream v1
branch and docs pages lag the releases. Take `telethon_generator/data/api.tl`
from the telethon source tree of the release you want to match (or any
fresher TL schema text). `schema status --probe` is the ground truth when no
fresher text exists.

Patch the drift — generates deserialization-only classes for the constructors
missing from the installed telethon and registers them in telethon's runtime
lookup table. Gated behind developer mode; prints what it is about to do first:

```bash
telethon-cli schema patch --schema-file path/to/api.tl --dry-run
telethon-cli schema patch --schema-file path/to/api.tl --yes
telethon-cli schema patch --schema-file path/to/api.tl --probe @somechannel --yes
```

Notes:

- The artifact is a single generated file, `.telethon-cli/tl_patch.py` at the
  project root. It is applied automatically at startup for every subsequent
  command in the project. Delete the file to undo.
- Patched constructors are receive-only: sending them back is not supported.
- Re-run `schema patch` after upgrading telethon (the override detects the
  upgrade and disables itself).
- Constructors newer than the newest obtainable schema cannot be synthesized;
  the probe lists such ids as unpatchable.

## Commands that cannot outlive one run

Every command connects, runs and disconnects. A few commands therefore cannot
do what their Telethon method does in a program that stays alive. They stay,
for the one-to-one coverage, and `--help` says so next to them.

- `base is-connected` connects with the current settings and answers for real:
  `false` means the connection could not be made.
- `base set-proxy --proxy <url>` takes a proxy URL like the `--proxy` flag of
  the other commands, applies it and connects through it, to tell whether it
  works:

  ```bash
  telethon-cli base set-proxy --proxy socks5://user:pass@host:1080 --output json
  ```

  ```json
  {"connected": true, "proxy": "socks5://user:***@host:1080"}
  ```

  A proxy it cannot connect through is refused with exit code `2`. The next
  command still reads its proxy from `--proxy` or `TG_PROXY`.
- `base disconnect` has nothing to disconnect in a fresh process: it says so,
  as `{"connected": false, "disconnected": false}`, and leaves the saved
  session untouched.
- `dialogs conversation` and `account takeout` return an object bound to the
  live client, which is gone when the command ends.
- `updates on`, `updates add-event-handler` and `updates remove-event-handler`
  register handlers in a process that ends with the command.

`registry public` carries the same note on each of these commands, as a `note`
field.

## Release Process

Build and validate release artifacts locally before uploading:

```bash
rm -rf dist build src/*.egg-info
python -m pip install --upgrade build twine
python -m build
python -m twine check dist/*
```

Optional local smoke-test from the built wheel:

```bash
python -m pip install --force-reinstall dist/*.whl
telethon-cli --help
python -m telethon_cli registry public --output json
```

Upload to TestPyPI first:

```bash
python -m twine upload --repository testpypi dist/*
```

Verify installation from TestPyPI:

```bash
python -m pip install --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple telethon-cli
telethon-cli --help
python -m telethon_cli registry public --output json
```

Then upload the same artifacts to PyPI:

```bash
python -m twine upload dist/*
```

When `twine` prompts for credentials, use username `__token__` and your
`pypi-...` API token as the password. Keep PyPI tokens out of the repository
and provide them through the environment or `twine` prompt.

### PyPI Token Scoping

PyPI API tokens can be **account-wide** or **project-scoped**:

- **Project-scoped** tokens only allow uploads to the specific project they were
  created for. A token scoped to `telethon-cli` cannot upload `direct-cli` —
  you will get **403 Forbidden**.
- **Account-wide** tokens allow uploads to any project under your account.
- For the **first publication** of a new project, you **must** use an
  account-wide token (project-scoped tokens cannot be created until the project
  exists on PyPI).
- After the first successful upload, create a project-scoped token at
  https://pypi.org/manage/account/token/ and replace the account-wide token in
  `.env`.

For every subsequent release, bump `version` in `pyproject.toml` before
building. PyPI rejects uploads for versions that already exist.

You can also keep PyPI credentials in the project-local `.env` file, because
`.env` is gitignored in this repository. The release helper script reads `.env`
automatically and publishes with `twine`:

```dotenv
TWINE_USERNAME=__token__
TEST_PYPI_TOKEN=pypi-...
PYPI_TOKEN=pypi-...
```

```bash
chmod +x scripts/release_pypi.sh
./scripts/release_pypi.sh testpypi
./scripts/release_pypi.sh pypi
./scripts/release_pypi.sh all
```
