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
on a client that is connected but not logged in yet. Each one is one step of
Telethon's sign-in, so they are run in sequence: `auth send-code-request --phone
…` answers the code, and `auth sign-in --phone … --code …` needs the
`--phone-code-hash` it answered. `auth sign-in --bot-token …` signs a session
in as a bot. `auth qr-login` prints a login link on stderr and waits until it
is opened; if the link expires first, the command exits with `2`. "Signing in"
below has the sequences that work, with 2FA and without a terminal.

Typical first-run flow:

```bash
python -m pip install -e '.[floodgate]'
telethon-cli login
telethon-cli users get-me --output json
```

To remove the saved session and force a fresh login next time. The session
file carries the `--session` name with `.session` appended, unless the name
already ends with it (Telethon's own rule, so `--session with.dot` is the file
`with.dot.session`), and `logout` removes exactly that file and its
`-journal`, `-shm` and `-wal` companions, whatever dots are in the name or its
directory. A neighbouring file of another name is never touched:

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

## Signing in

Every command runs in its own process, so a sign-in that Telethon does inside
one program is a sequence of commands here. Each step connects without signing
in, and a step that lacks what it needs exits with `2` and says what — never
with a traceback, and it never asks Telegram for the code again on its own.

**By phone, without a terminal.** Have the code sent, then sign in with it and
the hash the first command answered:

```bash
telethon-cli auth send-code-request --phone +15551234567 --output json
telethon-cli auth sign-in --phone +15551234567 --code 12345 --phone-code-hash "…" --output json
```

The first command answers Telegram's `SentCode` (abridged):

```json
{"phone_code_hash": "…", "type": …}
```

`--phone-code-hash` is required with `--code`: Telethon keeps the hash of the
last code request in memory, for the client that made it, and that client is
gone by the next command. `auth sign-in --phone …` on its own has the code
sent, like `auth send-code-request`.

**With two-step verification.** On an account with 2FA, the sign-in above,
`auth qr-login` and `auth start` stop where Telethon asks for the password. The
command goes on
with the `--password` it was given, with `--2fa-password` (or `TG_PASSWORD`),
or with a prompt where there is a terminal. With none of these it exits with
`2` and names the next step. The same call finishes the login from a script;
it is what Telethon's `sign_in` documents for a sign-in that stopped at the
password:

```bash
telethon-cli auth sign-in --password "<2FA password>" --output json
```

**With a terminal.** `telethon-cli login` asks for the phone number, the code
and the 2FA password itself. `auth start` is Telethon's own dialogue for the
same: its questions are asked on the terminal and its "Signed in" line goes
to stderr, and stdout is one result, naming the account and saying whether
this run signed it in (abridged):

```json
{"authorized": true, "signed_in": true, "session": "/project/.telethon-cli/session", "user": {"_": "User", "id": 123456789}}
```

Wherever the phone number or the code is not given, `auth start` reads it
with Telethon's own prompt, so without a terminal it signs in only what asks
nothing by hand: a bot token, a session that is signed in already, or `--phone`
together with a `--code-callback` that reads the code without a terminal.
Anything else on a session that is not signed in exits with `2` before any
code is sent, instead of sending a code it cannot read. Without a terminal,
give it a bot token, or use the sequences above.

**A session that is signed in already is never switched to another account.**
`login --bot-token …`, `auth start --bot-token …` and `auth sign-in
--bot-token …` then keep the current account and say so on stderr: the first
two answer `"signed_in": false`, `auth sign-in --bot-token` answers with the
account itself. The token is not used and never printed. To sign in as
another account, use another `--session` or run `telethon-cli logout` first.

**The recovery address.** `auth edit-2fa --email …` makes Telegram send a code
to the new address, which `edit_2fa` asks a callback for and a flag cannot
carry. Where there is a terminal the command asks for the code; where there is
none it exits with `2` before anything is sent. To set the password alone,
leave `--email` out.

### Checking a session

`users is-user-authorized` connects and answers for the saved session, `false`
or `true`, and never starts a login: a check cannot change what it checks.
Every other command signs in first when the session is not signed in, and asks
for the phone number and the code where there is a terminal. For Telethon's own
answer without that, add `--no-auto-login`: the command then runs on a client
that is connected but not signed in, and no login is started.

```bash
telethon-cli users get-me --no-auto-login --output json   # null until the session is signed in
telethon-cli users is-bot --no-auto-login --output json   # null until the session is signed in
telethon-cli users get-peer-id --peer -1001234567890 --no-auto-login   # -1001234567890
telethon-cli users get-input-entity --peer me --no-auto-login         # {"_": "InputPeerSelf"}
```

A peer is resolved in two ways. Without the network: an id, `me` as an input
entity, and an entity the session file already knows. Over the network:
everything else, such as a `@username` the session has not seen, a phone
number or an invite link. The network needs a signed-in session: with
`--no-auto-login` such a command exits with `2` and says to drop the flag, and
without the flag it signs in first, like every command.

### What Telethon 1.46.0 cannot do

- `auth sign-up` cannot run: Telethon refuses every sign-up, because
  third-party applications cannot register accounts (telethon issue #4050).
  The command exits with `2` before a client exists. `--help` and `registry
  public` say so next to the command, and the same for `dialogs edit-folder`,
  whose `--unpack` cannot run either ("Known upstream gaps").
- These flags stay for the one-to-one coverage, and `--help` marks each as
  having no effect: `auth send-code-request --force-sms` and `auth start
  --force-sms` (deprecated; the code is not sent as an SMS), `auth start
  --first-name` and `--last-name` (for the sign-up that is refused), `chats
  iter-participants --aggressive` and `chats get-participants --aggressive`,
  `messages forward-messages --as-album`, `uploads send-file --allow-cache`
  and `uploads upload-file --use-cache`. `auth send-code-request
  ---retry-count` is Telethon's own count of a re-requested code, not a retry
  setting; leave it out.

The refusal and its note read the installed Telethon: a build that signs up
drops them by itself. A build that gives one of these parameters its effect
back turns the test suite red, until its entry is gone.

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
  'abc'`), and an integer parameter takes an integer only.
- **Booleans are `true` or `false`** (also `1` or `0`): `--link-preview false`.
  Anything else is refused.
- **`null` is allowed only for a parameter that takes no text and whose
  Telethon default is `None`**, where it means "not set": `--parse-mode null`,
  or `--limit null` on `get-messages` and `iter-messages`, which asks for the
  whole history. For any other parameter `null` is text — a file named null is
  a file.

`messages get-messages` reads one message unless you ask for more — the same
default as `client.get_messages(chat)` in Python, which the flag call no
longer loses: `--entity me` without `--limit` means `--limit 1`, for the flags
and for `--args-json`/`--kwargs-json` alike. A limit given as the second
`--args-json` argument (`["me", 5]`, `["me", 0]`, `["me", null]`) is a given
limit, like `--limit 5`. A `--min-id` + `--max-id` pair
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
  Telethon's button constructors, named by `type`, with its arguments:

  ```bash
  telethon-cli messages send-message --entity me --message "Choose" --buttons '[["OK", "Cancel"], [{"type": "url", "text": "Site", "url": "https://example.org"}]]'
  ```

- `--filter` takes the name of a filter class: `ChannelParticipantsAdmins`,
  `InputMessagesFilterPhotoVideo`, and so on. An unknown name is refused with
  the list of valid ones.
- `--key` and `--iv` take hex: `00ff`.
- A `$ref` or `$call` under `telethon.tl.types` is always allowed, because
  those are plain constructors:
  `--entity '{"$call": {"path": "telethon.tl.types.PeerUser", "args": [7]}}'`.
  Anywhere else, `$ref` and `$call` still need developer mode.

What a flag cannot carry at all, such as a callback or an event builder, is
refused with a message that says so, and `--help` marks the flag.

`--help` also says what every flag carries: `text`, `an integer`, `a number`,
`true or false`, or the form of an object.

`--args-json` and `--kwargs-json` are not affected: they carry values that are
already JSON. Positional JSON follows the method's own order, `self` not
counted: `--args-json '["me", 5]'` on `get-messages` is `--entity me --limit 5`.

Everything a command was given — flags, `--args-json`, `--kwargs-json` and the
`-file` forms — is checked against the method's signature before a client
exists. A missing parameter, one given both positionally and by flag, an
unknown `--kwargs-json` name or too many positional arguments exit with `2`,
name the parameter, and never connect, sign in or send:

```bash
telethon-cli messages send-message --message hi
# exit 2: Invalid arguments for telethon.client.messages.MessageMethods.send_message:
#         missing a required argument: 'entity'
```

The send guards read the same call: an album given to `uploads send-file` in
`--args-json` (`["me", [file, file]]`) is refused with `--buttons` or `--ttl`
like one given by `--file`.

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

## Downloads

`download-file`, `iter-download` and `download-media` take an input that is
not text, and where the output goes differs between the commands. `--help`
says what each of their flags carries.

**What works without developer mode.**

- `download-profile-photo --entity <user, chat or channel>`: it reads the
  photo from the entity itself and needs no location.
- `download-media --message <Bot API file id>`: the file id names the document
  or photo.
- A location without a file reference, such as a profile photo's
  `InputPeerPhotoFileLocation`, as a `$call` of `telethon.tl.types`.

**The file location.** `download-file --input-location` and `iter-download
--file` take a location, never a path: text is refused with exit code `2`
before a client exists. Telethon opens the output file before it reads the
location, so a wrong one used to empty that file and then fail. A location is
an input file location of `telethon.tl.types`, or the `Document` or `Photo`
itself, given as a `$call`.

A document or photo of a message has a `file_reference`, and a file reference
is bytes. A `$call` takes JSON, so the bytes come through
`builtins.bytes.fromhex`, which is allowed in developer mode only. **Without
developer mode, `download-file` and `iter-download` have no usable location
for such a document or photo, and neither does the `$call` form of
`download-media --message`.** A reference that is not bytes (the text `""`,
`null`, a number) is refused with exit code `2` before a client exists:
telethon sends it unchecked, after the output file was opened.

```bash
telethon-cli downloads download-file --input-location '{"$call": {"path": "telethon.tl.types.InputDocumentFileLocation", "kwargs": {"id": 123, "access_hash": 456, "file_reference": {"$call": {"path": "builtins.bytes.fromhex", "args": ["…"]}}, "thumb_size": ""}}}' --file report.pdf
```

`id`, `access_hash` and the hex of `file_reference` are in the output of
`messages get-messages`, under `media.document` of the message.

**The output.** `--file` is the path to write, and an existing file is
overwritten. Without it:

- `download-file` answers the bytes, as hex: `{"__type__": "bytes", "hex": …}`.
- `iter-download` answers the chunks in order, each in the same form, however
  Telethon fetched them (`--chunk-size`, `--offset`). On its indirect branch
  they used to come back as `<memory at 0x…>`.
- `download-media` saves the media in the current directory under its file
  name (`document_<date>` if it has none) and `download-profile-photo` under
  the profile's name, and answers the path. For their bytes pass the type
  itself, `--file '{"$ref": "builtins.bytes"}'` (developer mode); the text
  `bytes` is a path, like any other text.
- With a path, `download-file` answers `null`: the file is the result.

**The media.** `download-media --message` takes the media itself. A message id
is not looked up: a number, or text that is no Bot API file id, is refused
with exit code `2` instead of Telethon's silent `null`. The media is a Bot API
file id, or the message's `MessageMediaDocument` or `MessageMediaPhoto` as a
`$call` of `telethon.tl.types`. That form carries the document's file
reference, so it needs developer mode like the location above:

```bash
telethon-cli downloads download-media --message '{"$call": {"path": "telethon.tl.types.MessageMediaDocument", "kwargs": {"document": {"$call": {"path": "telethon.tl.types.Document", "kwargs": {"id": 123, "access_hash": 456, "file_reference": {"$call": {"path": "builtins.bytes.fromhex", "args": ["…"]}}, "date": "2026-01-01 00:00:00", "mime_type": "application/pdf", "size": 1234, "dc_id": 2, "attributes": []}}}}}}' --file report.pdf
```

`iter-download --limit` counts chunks, and `0` is refused (see "Known
upstream gaps").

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
- A file that is not uploaded in this call — an http URL, a Bot API file id
  or a media object that is already on Telegram, given to `uploads send-file
  --file` or `messages send-message --file` — goes into the request as it is.
  Telethon 1.46.0 takes none of the options of an upload for it: `--voice-note`,
  `--video-note`, `--supports-streaming`, `--mime-type`, `--file-size`,
  `--attributes`, `--thumb` and `--nosound-video` go nowhere, and so does
  `--force-document` for a file that is already on Telegram.
- A file uploaded in this call does not take every option either. A photo
  (`.png`, `.jpg`) goes out as the photo alone: it takes its size and its
  progress, but `--mime-type`, `--attributes`, `--thumb`, `--voice-note`,
  `--video-note`, `--supports-streaming` and `--nosound-video` go nowhere. A
  document takes `--voice-note` always, `--video-note` and `--supports-streaming`
  only as a video by its name that is not forced into a document, and
  `--nosound-video` only under a video mime type. An album takes
  `--supports-streaming` only when one of its files is sent as such a video,
  its progress callback only when one is uploaded here, and `--force-document`
  only when one is not already on Telegram.
- The CLI refuses such a command with exit code `2` before a client exists and
  names the flags. Not refused, because Telethon honours them: an image URL
  with `--force-document` (it becomes a document), an uploaded video with the
  video options, an uploaded document with `--voice-note`, and an album with
  an uploaded video and `--supports-streaming`.
- A `types.Message` object, given as `messages send-message --message` (it
  takes a `$call`), is sent with its own text and entities: `--parse-mode` and
  `--formatting-entities` never reach it, nor does `--link-preview false` when
  it carries a web page. One that carries other media is resent through
  `send_file`, which leaves `--noforwards`, `--clear-draft` and the other flags
  of the `--file` branch out of that request. The CLI refuses it with exit code
  `2` before a client exists and names the flags, like the next bullet. One
  without media goes to the text request, which keeps `--noforwards`.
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
- `downloads iter-download --limit 0` does not work with Telethon 1.46.0:
  `iter_download` computes `offset % limit` before its first request and
  divides by zero. The CLI refuses the command with exit code `2` before a
  client exists and says why; any other limit runs as Telethon runs it.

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
  `false` means the connection could not be made; the reason is printed on
  stderr, and the exit code is `0` because `false` is the answer. A setting the
  CLI refuses, such as an invalid `--proxy` URL, still exits with `2`.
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
