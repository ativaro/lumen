# Lumen desktop service

`lumen-service` is Lumen's one desktop service: a user process per session that does the work the
Qt processes leave to Rust: the memory (`src/recall.rs`, its learning `src/learning.rs`, ranked by the
shared crate `native/memory`) and its meaning search (`src/memory.rs`), the conversations with
the OpenCode engines it runs for the Qt views (`src/engine.rs`, `src/turn.rs`, with the shared crate
`native/engine`) in the user's persona (`src/persona.rs`, with the shared crate `native/persona`),
the HTTPS connection to the user's Lumen Server (`src/bridge.rs`) and the notebook core of Lumen Notes
(`src/notebook.rs`). It takes no arguments; the Qt side's bindings `files/lumen_service.py`,
`files/assistant_backend.py`, `files/lumen_connect.py`, `files/wissen_data.py` and
`files/lumen_memory.py` start it on demand. `lumen-service learning-mcp <event.json>` is the learning
engine's tool server (below).

## Socket, lock and peers

- `$XDG_RUNTIME_DIR/lumen/service.sock`, socket 0600 in a folder 0700. The service refuses to start
  when `XDG_RUNTIME_DIR` is unset or not absolute, or when it or `lumen/` is a link, belongs to
  another user or is open to group or others; it never falls back to a shared place.
- `lumen/service.lock` keeps one service per user: a second one finds it locked and leaves at once.
  With the lock held, a socket left by a killed service is replaced.
- Every connection is checked with `SO_PEERCRED`; one from another user is closed unanswered. The
  binding checks the service's user the same way before it sends anything.

## Chat notifications with a reply field

`lumen-service chat-notices` (`src/notices.rs`) is a child of the server connector (`files/chat_reply.py`)
on two pipes; nothing on the socket reaches it and no socket request carries reply text. It shows the
notification of a chat message through `org.freedesktop.Notifications`, with a reply field only where
`GetCapabilities` names `inline-reply`, and takes a signal only from the connection that answered `Notify`.
For each answer it makes the key (a number of that notification and the words), asks the connector to send
it, repeats an unclear try once with the same key and names why one failed. The connector sends it as the
chat window of this desktop does: through the open window's own session (`chat-reply.sock` in the
service's runtime folder, with the proof of the running service), or, without a window, through a session
of its own. A second chat session would end the open window's, so it never takes one beside a window.
When the input ends, a notification that still has a reply field becomes an ordinary one.

## Managed engine check

`lumen-service engine-package` reads the same selection as the conversation service without
starting or replacing a running service. A V2 history still selects V2 if its executable disappears.
The result includes the managed path, version and repair flag. For V2 the client also supplies
the pinned archive details for supported platforms. Setup checks the archive, then runs
`lumen-service engine-package verify <file>` before executing the staged program. Only a
verified executable with the expected version replaces the previous file. The updater still checks
the program when the installer fingerprint is unchanged. Existing V1-only profiles stay on V1.

## Protocol

One JSON request per connection, ended by a newline or by the client closing its sending side; one
JSON answer (ended by a newline), then the service closes the connection. `notes.attach` sends the
bytes it names in `size` after its request's newline. `engine.turn`,
`bridge.receive` and `bridge.events` instead answer with one JSON line per event until their last; the client
keeps its side open (and may send lines of its own to a turn, below). Requests and answers carry `"v": 1`. A request without it or in
another version gets `{"v":1,"error":"unsupported_version"}` and nothing is done. Other errors:
`invalid_request` (no JSON object, or an `engine.*` request the service cannot read) and
`unknown_op`. A refusal the view shows is `{"v":1,"failed":"<text in the window's language>",
"reset":false}`; `reset: true` means the conversation must start anew (the server binding changed).

| Request | Answer |
|---|---|
| `{"v":1,"op":"hello"}` | `{"v":1,"build":"<SHA-256 of the running program>"}` |
| `{"v":1,"op":"quit"}` | `{"v":1}`; socket and lock are freed before the answer, then the service ends |
| `{"v":1,"op":"pairing.read","path":"/…/lumen-server/connection.json"}` | `{"v":1,"pairing":"<the file's text>"}`, `"pairing":null` without one, or `{"v":1,"failed":"unusable"}` |
| `{"v":1,"op":"kept.read","scope":"<64 hex digits>"}` | `{"v":1,"text":"<what Chat & Meet kept for it>"}` (empty without one), or `{"v":1,"failed":"unusable"}` |
| `{"v":1,"op":"kept.write","scope":"<64 hex digits>","text":"…"}` | `{"v":1,"ok":true}`; an empty text takes the file away; at most 4 MiB |
| `{"v":1,"op":"kept.forget"}` | `{"v":1,"ok":true}`; the whole folder goes (the pairing ends) |
| `{"v":1,"op":"launcher.count","app":"lumen-chat","count":3}` | `{"v":1,"sent":true}`; `"sent":false` without a session bus; `{"v":1,"failed":"unusable"}` for an `app` that is not `lumen-` and a name's letters, digits and dashes, or a `count` that is no whole number from 0 |
| `{"v":1,"op":"desktop.account_role","seat":"used","user":{"account_role":"member"}}` | Display only, after the app verified its own profile. Returns `role` as `admin` or `member` for a personal ticket with a known value, otherwise null. No lookup, storage or authorization. |
| `{"v":1,"op":"memory.search","home":"/…/memory-search","checksums":["<model>","<tokenizer>","<runtime>"],"path":"/…/memory-index/<key>.sqlite3","query":"Wann war der Arzttermin?","entries":[{"id":"m3","revision":"1","title":"Arzttermin 3","text":"…","digest":"…"}]}` | `{"v":1,"ready":200,"total":200,"mode":"hybrid","reason":"","scores":[["m3","1",0.62]],"excerpts":[["m3","1","…"]]}`, or `{"v":1,"mode":"text","reason":"unavailable","scores":[]}` |

`pairing.read` is the only reader of a pairing (`files/lumen_connect.py`'s `read_config`, for every
profile of the connector, `--config-dir` included): the user's own regular file of at most 64 KiB, 0600,
not a link, with a plain `https://host[:port]` address, a device ID as the server issues it and a
token of printable characters. The answer carries the file's text, so the connector keeps its key
order when it saves the pairing again.

`kept.*` keeps the text of one window of Chat & Meet over its restart (`files/server_chat_keep.py`): the page's drafts and its
unsent messages, never a file, one text per server, account and device, in `chat-kept/<scope>.json` beside the pairing
(folder 0700, file 0600, the user's own, no link; written to a temporary file, synced and renamed; a text is kept only while
the pairing is there). The window makes the
`scope` (SHA-256 of server, account and device) and hands the text over as it is; the service reads none of it and takes
no other path. `kept.forget` is called when the pairing ends (`files/lumen_connect.py`, `forget_kept`).

`launcher.count` puts a number on the icon of one Lumen app in the task manager and the launcher: it sends the session bus's
`com.canonical.Unity.LauncherEntry.Update("application://<app>.desktop", {count, count-visible})` (`count-visible` is false for 0), which
Plasma's task manager draws. The service keeps its connection to the bus for as long as it runs, because the task manager drops a
count when the program that sent it leaves the bus (`src/launcher.rs`). The connector tells it, after each synchronization of
the notices, how many chats of Lumen Chat & Meet have something new (`files/lumen_connect.py`, `announce_chat`), and 0 when the
pairing ends.

A later protocol version keeps answering `{"v":1,"op":"hello"}` and `{"v":1,"op":"quit"}`, so that an
older binding can still replace a newer service.

### Engine conversations

Every `engine.*` request names its engine and carries what only the Qt view knows:

- `engine`: `{"directory": "/abs", "env": {…the view's environment…}, "project_config": true,
  "research": false, "environment": {…}}` for an engine the service runs for this profile
  (`environment` is the short-lived learning engine's own profile), or `{"url":
  "http://127.0.0.1:<port>", "password": "…", "directory": "/abs", "env": {…}}` for an engine the
  caller runs. The persona reads the pairing from the configuration folder of `env`.
- `store`: the view's Store, `/…/lumen.sqlite3`.
- `policy`: the model policy (`modelPolicy` of the Store); a local-only policy pins its model.
- `texts`: `{"language": "de"|"en", "catalogue": "/…/files/translations/en"}`. The German source text
  is the key, English values come from that catalogue (`src/texts.rs`), `{0}` are its placeholders.
- QSettings values (model, auto-approval) arrive as fields of the request; the service reads no INI.

| Request | Answer |
|---|---|
| `engine.info` with `env` | `{"version":"1.18.34","managed":"/…/lumen/engine/1.18.34/opencode","binary":"<program it would start>"}` |
| `engine.start` | `{"engine":{"database":"lumen"\|"inherited"\|"default","binary":"…","startup":{"outcome":"ready","elapsed_ms":420}}}`; a failed start answers `failed` with `engine.startup` = `{"outcome","hint","elapsed_ms","captured_bytes","exit_code"?,"process_error"?}` (classes only, never output) |
| `engine.call` with `method`, `path`, `body` | `{"data":…,"diagnostic":{counts only},"facts":{"opencode_endpoint"\|"anonymous_opencode":bool}}`; only `GET /config`, `/config/providers`, `/provider`, `/provider/auth`, `/mcp`, `/skill` pass |
| `engine.connect` with `provider`, `key`, `model`, `method`, `address`; lines until `end`, cancelled by `{"op":"cancel"}` or by closing | saves the key or runs the browser sign-in, asks a model one fixed question, takes back what did not answer: `{"event":"browser","url":…,"instructions":…}`, `{"event":"testing"}`, `{"event":"end","ok":true,"model":"<provider>/<model>","name":…,"price":{"input":…,"output":…},"server":{"url":…,"models":[…]}}` (on the engine of the 1 series only `"tested":false`) or `{"event":"end","ok":false,"message":…,"asked":bool,"provider":…}` / `"cancelled":true,"kept":bool`. One attempt per provider at a time; `opencode/lumen-ai-attempt.json` beside the engine's database names what to take back if the service ends during one. Never the provider's words |
| `engine.sessions` | `{"sessions":[…]}`: this directory's Lumen conversations of the current server binding |
| `engine.conversation` with `session` | `{"messages":[…],"permissions":[…],"questions":[…],"busy":bool,"background":bool,"status":"…","reply_error":"…"\|null}` after checking the session belongs to this view. `busy`: the session or one its agents started works or asks. `background`: a subagent or shell command of the conversation still runs; a view that is not busy then looks again every few seconds, and a look that fails is only told. Where such work was lost with its engine (a restarted service), `status` says so until the conversation goes on. An engine that does not say in two seconds what it runs has lost nothing: `background` stays true |
| `engine.reply` with `kind` (`permission`\|`question`), `id`, `allow` or `answers` | `{}` |
| `engine.stop`, optionally with `session`, `closing`, `left` (booleans) | `{}`; the view is done with the conversation or with its engine. The profile's engine ends unless a turn uses it or it runs something that is not of the named conversation; an engine that goes on has that conversation's commands and working sessions ended, and nothing else. An engine that does not answer is asked until it does or has ended, also for a conversation the view left. Once a later turn of the conversation can reach the engine, only the commands from before the stop still end there and none of its sessions is interrupted. A broken or changed server binding ends the engine here too, whatever it runs. Also in another engine that still runs some of them (the folder or the processing changed since). With `closing` (nobody said stop: the view goes, or a failure ended it) an engine that ends takes its commands with it unfinished, and the conversation says so when it is opened again; a conversation another view's turn runs in is left alone, with its engine. With `left` (a conversation the view left earlier, or one this conversation went on from with another persona or memory) only engines that still run something of it, or do not say in time, are concerned |
| `engine.turn` (below) | events |

The settings view and the conversations' preset menus use the persona operations:

| Request | Answer |
|---|---|
| `persona.catalog` with `texts` | `{"presets":[{"id","title","description"}],"fields":[{"id","title","options":[{"id","title"}]}]}` in the request's language |
| `persona.preview` with `texts`, `profile` (JSON text) and `choice` (a preset whose traits replace the profile's, or empty) | `{"profile":{…the profile it stands for…},"preview":"<illustrative answer>"}` |
| `persona.choose` with `store`, `session` and `choice` (a preset or empty) | `{}` once `persona/session/<session>` is written, or `failed` |

`engine.turn` carries `message` (`msg_…`, made by the view), `session` (empty for a new one), `text`,
`memory_text` (what the memory is searched with, else `text`), `files` (`[[path, mime], …]`), `agent`,
`title`, the mode flags `proposal`, `memory_context` (a proposal that still gets the memory),
`project_task`, `web_research`, `screen_guidance`, `read_only`, `background`, `presentation`,
`rich_results`, `context_data`, `screen_image` (base64 PNG up to 12 MiB), `model`, `auto_approve` and
`persona` (below). The service first prepares the memory (not for proposals without `memory_context`,
project tasks or the screen companion; below), checks the image, makes the persona of a conversation
in the user's style (not for proposals, project tasks or the screen companion), writes the mode's
system text followed by the persona's style text and the memory's context block, chooses the model
under the policy (`GET /config`, `/config/providers`, `/provider` as needed), checks an existing
session or creates one whose permissions match the mode, then sends the prompt exactly once
(`lumen_engine::response`). The learning engine's own turns (`learning`, below) are the service's.

`persona` carries the view's QSettings: `{"profile": "<personaProfile, JSON text, keys in any
order>", "override": <personaLocalOverride>, "choice": "<the conversation's preset or empty>"}`.
Without a pairing (`lumen-server/connection.json` of the view's configuration folder, read without
following links, only when private and valid), or with `override`, the local profile applies; else
the account persona the server answers on `/bridge/persona` (each step within 3 s, all within 5 s),
or, while it cannot be read, the default style with the event `persona` (`notice`: "Konto-Persona
nicht erreichbar · Lumen verwendet den Standardstil"). An unusable pairing fails the turn before any
engine starts ("Persona- oder Serverbindung nicht lesbar …"), one that changes while the account
persona is read fails it too ("… geändert …"). The service is the only writer of the conversations'
persona rows in the Store's `settings` table (nothing else is touched, a `user_version` above 3 is
refused, a lock is waited for up to 15 s): `persona/context/<session>` (the binding, revision and
preset the conversation was held with, as the earlier Python view wrote it) and
`persona/session/<session>` (its preset). A conversation whose row differs (another profile, account
persona, preset or pairing, or no row) continues in a new session: its `session` event then names
the new one with `created: true`.

Events: `memory` (`context`, the sources view's snapshot `{"version":1,"message_id","session_id","phase":
"loading"|"disabled"|"prepared"|"submitted","server_stamp","server_connection","sources":[…],"retrieval":
{…}}`, and the `notice` the view shows), `engine` (its facts), `persona` (`notice`), `session` (`id`,
`created`), `submitted`, `messages` (the newest hundred,
when they change; here and in `engine.conversation`, what the engine answers after compacting the
session names the person's prompt as `parentID`), `requests` (`permissions` not yet answered,
`questions`), `status` (`text`) and last
`end`: `{"ok":true,"answer":"…","status":"Bereit"}` (with `"learn":true` when the view is to ask
`memory.learn` for the message; with `"background":true` when a subagent or shell command of the
conversation still runs, or the engine already woke it for one), `{"ok":false,"failed":"…","provider":true}` for a
reply the provider refused, `{"ok":false,"failed":"…","reset":…}` or `{"ok":false,"cancelled":true}`.
The view may send `{"op":"cancel"}` and `{"op":"auto_approve","enabled":bool}`. Cancelling, or the
view closing the connection (it ended or crashed), aborts the run (`POST …/abort`) and cancels the
commands it started, also those of an engine that answers only later; a view that is gone takes its
conversation's earlier work along unless another view's turn waits in it. Nothing is sent again. With auto-approval each open permission
of the session and of its agents' sessions is allowed once, never for proposals or the screen
companion. An engine that goes idle without a reply fails the turn after 15 seconds; the policy's
`timeout_seconds` (30 to 7200, default 900) bounds the reply.

The engine's `subagent` runs on after the answer that started it and wakes the session with its
result: such a turn ends only once no session of the conversation works, twice in a row. A shell
command in the background does not hold the turn; the engine wakes the session when it ends, and
`engine.conversation` shows that answer. `engine.conversation`, `engine.sessions` and `engine.reply` take
the running engine as it is; they never replace one that is slow to answer. A conversation is looked at
where it still works or runs something, and a permission or question is answered where it was asked,
whatever engine the request would start today. Engines share their database and so list each other's
jobs: an engine counts a shell command it knows (`GET /api/shell/<id>`) and a subagent whose session it
runs. An engine that does not answer such a look within two seconds is passed over, unless it is the
turn's own or the request is `engine.stop`, and nothing is ended or called lost for its silence. Stopping a turn cancels the shell
commands it started and interrupts the conversation's sessions until none works; a stopped or failed
turn still says `"background":true` when something from before runs on. It ends its engine only when
no other turn holds it and nothing runs in it. A changed or broken server pairing ends the turn
within half a second.

### Memory

The memory of the earlier `files/lumen_memory.py`, `memory_projects.py`, `knowledge_context.py`,
`memory_local.py`, `memory_index.py`, `memory_learning.py`, `memory_agent*.py` and `memory_bridge.py`,
once, in Rust (`src/recall.rs`, `src/learning.rs`). It is Lumen's own notebook `<state>/lumen-memory`
(through `src/notebook.rs`, locks `memory-state.lock` before `wissen.lock`) with the Store rows
`memory/namespace`, `records`, `tombstones`, `options`, `shares`, `forgotten`, `proposals`,
`project-folders`, `revision`, `privacy_revision`, `search_status` and `session/<id>`, the shares of the
user's notebook, the project folders (Lumen projects from `tools_data`' `workbench` library), the
paired server's mirror `~/.config/lumen-server/memory.sqlite3` (read only, for the stamp) and the
meaning search's index rows `memory-index/*.sqlite3`. Everything is written as the Python code wrote it:
the same keys in the same order, `json.dumps`' spelling, the same calls of the clock and the random
identifiers. Every request carries `store` (the state folder), `env` (the view's environment: its
configuration, data and tools folders, `LUMEN_MEMORY_HOME`) and `texts`; it runs on a thread of its own
and answers `{"result": …}` or a refusal as `notes.*` refuses (`kind`, `errno`, `filename`).

| Request | Result |
|---|---|
| `memory.options` / `memory.status` / `memory.model` | the options / the meaning search's state (`disabled`, `not_installed`, `ready`, `hybrid`, `indexing`, …) / `{"version","files":{path: SHA-256},"home"}` |
| `memory.stamp` | `{"stamp":[enabled, privacy revision, server mirror's stamp(, project folders)],"server":"<the mirror's stamp>"}` |
| `memory.open` / `memory.identity` with `path` / `memory.record` with `note` | `{"namespace","root","identity"}` / the portable ID / the note's record |
| `memory.configure` (`enabled`, `learn`, `expected`, `solutions`, `automatic`), `memory.scan`, `memory.migrate` (`dry_run`), `memory.remember`, `memory.write`, `memory.restore`, `memory.forget`, `memory.share`, `memory.allow`, `memory.eligible` (`directory`, `query`, `limit`), `memory.prepare` (`query`, `directory`), `memory.valid_prepared`, `memory.apply`, `memory.propose`, `memory.proposals`, `memory.review`, `memory.project_info`, `memory.project_configure`, `memory.shared` (`path`, the view's `root` and `identity`) | as the methods of `lumen_memory.Memory` returned them |
| `memory.changed` (`invalidate`), `memory.save_record` (`note`, `meta`, `records`) | for the replication (`files/memory_sync.py`) and the Notes' moves, which hold `memory-state.lock` themselves |
| `memory.verify` with `home` | the mode a search on an empty index answers (`hybrid` once the model works) |

A turn's memory: a conversation whose `memory/session/<id>` row names another stamp (or a server note
used earlier at another revision) begins anew. The context is prepared (up to three times while the
memory changes meanwhile): local memories (allowed, current, of the scope; three preferences reserved;
ranked by `native/memory` with the meaning search's scores; excerpts; 18000 characters) and, with a
pairing, the account memory (`/bridge/memories/context?q=` and `/validate`, 3 s each) and the shared
server notes (`/bridge/knowledge-context?q=` and `/validate`, 3 s). An account memory that no longer
validates begins the conversation anew; one that cannot be reached fails the turn ("Server-Gedächtnis
nicht erreichbar …"). Each prepared result is a `memory` event with its notice ("Gedächtnis · 2
passende Quellen", a warning, or "Gedächtnis nicht erreichbar …"); the conversation's row is written
once the session is known.

`memory.learn` with `message` (a turn that ended with `learn`), `view` (the view's name for its queue),
`model` and the view's `engine`, `store`, `policy` and `texts` answers `{"event":"memory","notice":…}`
lines and last `{"event":"end"}`. Each view learns one turn after the other, at most four waiting;
closing the connection ends it. Locally, the view's engine names its configuration (`GET /config`); under
a local-only policy the model's provider must be confirmed at a loopback address (as for a turn) before
learning starts. OpenCode 2 uses a separate temporary session with the original account in the
Lumen profile. The learning turn (60 s) may use only the skill and `lumen_learning_*` to read the
event and submit up to three candidates under the current consent and revision. Only local memory
has a writable revision. A paired “This device” turn can read account memory but never queues
learning, even if the account is unavailable. Server conversations follow the account settings.
`lumen-service learning-mcp <event.json>` serves the
two tools (`lumen_memory_learning_context`, `lumen_memory_learn`) as `bin/lumen_mcp.py`'s transport
did: at most 20 lines of at most 32768 characters, the same JSON-RPC answers, `result.json` (0600)
beside the event, every call refused once learning was switched off or the stamp changed.

Not as before: a malformed server answer of the wrong type (a number where a text belongs) is a
warning like a missing field, where Python failed the preparation with a `TypeError`; urllib's error
texts of an unreachable server are the bridge's; a relative folder is resolved against `/`, the
service's folder, not the view's.

### Lumen Server

The bridge requests carry the connection the caller uses: `server` (`https://host[:port]`), `token`
(the device token, sent as `Authorization: Bearer`; none for a pairing) and `ca_file`, and may name `language`
(`de` or `en`, the language of the caller's window), which the service sends as `Accept-Language`; nothing else
reaches that header. They are answered on the engines' thread, so a slow server never holds up a search or a turn.

| Request | Answer |
|---|---|
| `bridge.request` with `path` (with its query), `body` (the JSON text to POST, or `null` for a GET) and `timeout` (seconds) | `{"status":200,"reason":"OK","headers":[["content-type","…"],…],"body":"<base64>"}` for every status, a redirect too (it is not followed) |
| `bridge.receive` with `path`, `file` (absolute, must not exist yet), `limit` (bytes) and `timeout` | `{"received":<bytes so far>}` after every part, then `{"status":200,…,"size":n,"sha256":"<hex>"}`; a refusal answers like `bridge.request` |
| `bridge.events` | Holds `GET /bridge/events/stream`. A reset or a change to notifications or chat produces `{"changed":true}` (events within 300 ms are grouped). With `conversation` and `current` UUIDs it follows task changes instead. The device's paginated conversation list identifies the latest turn. An unchanged turn gets the same refresh signal, a new one gets `task` and the intervening `history`. On HTTP 403 or 404 the conversation is checked once through the task routes. No event content is forwarded. Closing the client cancels the channel. After an interruption the client reconnects and the initial reset covers missed events. |
| `bridge.request` as above, with `seat: true` and `proof` (the content of `$XDG_RUNTIME_DIR/lumen/seat-proof`) | Only for `POST /bridge/tasks`, `POST /bridge/apps/session-ticket`, `POST /bridge/tasks/<id>/approvals/proposal\|call\|tool/<id>`; any other method and path answers `{"error":"invalid_request"}`. The request chooses neither token, file nor target: the service takes server, token and CA from its own `connection.json` and the key from `seat.json` beside it. As above, plus `"seat":"used"` (sent with the key as the bearer), `"missing"` (nothing to lend: no usable key, or a `server` that is not the service's own pairing, or no pairing in its folder; sent as any other request, with the pairing's token, or with the request's own where the service has none) or `"rejected"` (the Server answered the key with 401, as a replaced key does and as a Server that knows no keys does: sent once more with the token, whose answer is the answer; a revoked device is refused twice). Any other answer, an error too, is the key's answer and is not repeated. Only a key that would be lent needs the proof: with a missing or wrong one the answer is `{"seat":"stale"}` and nothing is sent, so that the caller reads the proof again (the service it read it from has been replaced) and asks once more |
| `bridge.seat` with `server` | `{"seat":true}` or `{"seat":false}` (whether the service holds a usable key for that server); never the key |
| `bridge.trust` with `ca_file` | `{"pem":"<certificates>","only":true}` (the CA file alone) or `{"pem":"<the NSS store's Lumen CAs>","only":false}` (besides the system's) |

**The seat key** (`src/seat.rs`) is the person's own key of the desktop conversation. The Lumen Server issues it
when the person connects this desktop in her browser (`seat_token` in the confirmation; `lumen_connect.save_seat`
keeps it in `seat.json`, 0600, beside `connection.json`) and takes it only where a task is created, where a decision
of hers (allow or deny a proposal, a service call or a pending search) is sent and where the ticket of an app session is issued
(`AppSession.connect` asks for it): with it a task counts as typed by her, and so does every task of a session
issued with it, and her permission counts; with the device token alone (which every program on the computer may hold, an MCP
client or the local engine among them, and which can issue app sessions too) none of it does. The renewal of a
session (`session-renew`) and every other request send the device token. A connection made with `pair --file` or an
exported key has no `seat.json`: nobody confirms it in a browser, so it works, the conversation and every app
window show their one calm line, and the Server counts nothing it does as hers.

*What the service lends the key to.* Only the service reads the key: the file must be the user's own private regular
file, not a link, at most 64 KiB, naming the server and device of the pairing. A request cannot choose where the key
goes: the service reads the pairing and the key in its own configuration folder (`$XDG_CONFIG_HOME/lumen-server`),
sends only to that server, and only the requests above. A request must also carry the proof of the running
service (`seat-proof`, a private file of its runtime folder, new at every start), which `lumen_service.seat_proof`
reads for the Qt side. The proof makes the socket as strong as the user's files: a program without access to them
(a sandbox that reaches the socket) cannot send as her. It does not tell the person's conversation from another
program of the same user.

*What this does not do.* Any program that runs as the same user and may read the user's files can read `seat.json`
and the proof, and with the proof can ask the service to send as her; a program inside the Qt process can do the
same. The local engine has no file system sandbox, so its tools can. The separation keeps out a program that was
handed the device token alone (the engine's MCP entry and `mcp-config` carry only that): it cannot pass for her,
when creating a task, granting permission or issuing its own app session. It still writes what the capabilities of
the device allow: its direct MCP tool calls follow the grant of the device, not the key. No answer to the Qt side and no log
carries the key (the service writes none of its requests; `Answer.seat` says only what it did), and the engine's
configuration (`src/engine.rs`) and `mcp-config` are made from `connection.json`, which never holds it. When the
person connects, the key runs once through the Python process of the connection dialog (`pairing_request`, then
`save_seat`) before it is in `seat.json`; in operation only the service reads and sends it. The command line `task`,
MCP and the synchronization send the device token only.

*The model of this computer.* The service also sends the key on its own, never lent to a request: with the
`model` field of the programs' poll and with the parts of a model answer (below). With the device token alone any
program of the computer could pass itself off as her model, read whole tasks and steer them.

*Servers that do not know the key.* A 401 for the key, whatever its text, is sent once more with the device token (and
only then): the key was replaced by a new pairing, or the Server is older or rolled back and knows no keys, and the
token still works there. A revoked device is refused with the token as well, so it gets two 401 and nothing more. The
401 of a route comes before it did anything, so the repeat cannot create a task or a ticket twice. Any other answer, a
403 or a failure, is the key's answer. The order of a roll-out is: the desktop update first (without a key it sends
everything with the device token, and an older Server ignores the request for a key at connecting), then the Server,
then connect once more. Rolled back to a Server that knows no keys, the conversation and the windows keep working with
the device token (their changes are proposals, as without a key); `seat.json` can stay.

A failure is `{"failure":"<kind>","reason":"…","errno":n|null}` with the kinds `url` (no plain HTTPS
address, user info included), `ca` (CA file unreadable or without a certificate), `connect` (name,
refusal, network, connect or TLS timeout, with the system's error number), `certificate`, `tls`,
`timeout` (no answer or no further part of it in time), `closed` (no answer at all), `incomplete`
(cut off), `too_large` and `file`. `lumen_connect.py` raises for each what urllib raised before:
`HTTPError` with status, reason, headers and body for a status outside 2xx, `URLError` for
`connect`, `certificate` and `tls`, `TimeoutError`, `http.client.RemoteDisconnected` and
`IncompleteRead`, `ValueError("Serverantwort ist zu groß.")`.

The rules are those of the earlier Python client: HTTPS only, HTTP/1.1 with one connection per
request (the parts of one model answer share one), no redirects, at most 23 MiB per answer (a refusal's body is cut
there; the poll that offers the model reads up to 24 MiB), every step (connect,
TLS, answer, each read) within `timeout` and the whole request within four times it. A download is
written to `file` (0600, created anew, never through a link) as it arrives, synced, and checked
against `limit`; a refusal, a failure or a client that closes its side (a cancelled view) removes it.
TLS is rustls with ring, as on the server (TLS 1.2 and 1.3). A connection with `ca_file` trusts that
file's certificates alone; without one it trusts the system's certificates (`SSL_CERT_FILE`,
`SSL_CERT_DIR`, else the system bundle) and the Lumen Server CAs the user trusted in the NSS store
(`~/.pki/nssdb`, else `~/.local/share/pki/nssdb`): `certutil -L` entries named `Lumen Server Local
CA` with twelve hex digits and trust `C,,`, each exported with `certutil -a` (five seconds each).
A server whose own certificate is byte for byte one of the trusted certificates (a self-signed
server certificate named as `ca_file`, also one marked as a CA as `openssl req -x509` makes it) is
trusted as it is, as OpenSSL trusted it for the earlier Python client. It is still checked as OpenSSL
checked it: its validity period; the name (an alternative name, or for a host name without
alternative host names the common name, never for an address); and, where the certificate limits
them, key usage (digital signature, key encipherment or key agreement) and extended key usage (TLS
server). Other certificates need a chain to a trusted one, as webpki checks it.

A pairing link may bring the public root of the Server's own certificate authority (`ca`, Base64 DER).
`files/lumen_connect.py`'s `pairing_request` uses it only where the system's certificates cannot verify the
Server: it keeps it as `ca-<hash>.pem` (0600) beside `connection.json` and names it as the connection's
`ca_file`; the request key leaves only after a handshake that passed. A `ca_file` in a Server's answer is
dropped. A kept file that no `connection.json` names counts for nothing. The managed engine speaks to the
paired server itself (`/mcp/`, `/api/skills/`) and gets the `ca_file` as `NODE_EXTRA_CA_CERTS`, besides its
built-in certificates (`src/engine.rs`). Where the session sets that variable to a readable file already (a
company proxy), the engine gets both in one file of the service's folder (`ca-<hash>.pem`, 0600), the
connection's certificate first; where that file cannot be put together (the connection's one is missing or
unreadable, or nothing can be written), the variable stays as the session set it.

Unlike the earlier urllib client, the bridge ignores the proxy variables (`https_proxy`, `all_proxy`
and the like) and always connects directly to the user's server, a deliberate choice.

### Programs for the Server

`lumen-service server-programs` and `server-programs run` (`src/programs.rs`) are commands of their
own, not socket operations. The first opens the person's list of MCP programs in its chooser
(`files/program_dialog.py`); an entry is pasted as `{"name":{"command":…,"args":[…],"env":{…}}}` and
stored with the command's full path in `lumen-server/programs.json` (0600), bound to the paired
server and device. At most 16; entering a name again replaces it under a new id.

The second is started by the server connection (`lumen_connect.py watch`) and ends when its input
closes. It asks the Server with the device token (with the seat key while this computer's model is
offered, below); nothing listens on the desktop. The Server has to answer as follows.

| Request | Body | Answer |
|---|---|---|
| `POST /bridge/programs/poll` | `{"programs":[{"id":"<32 hex>","name":"brave"}]}`, the whole current list (empty once after the last was removed) | `{"request":null}`, or `{"request":{"id":"<string>","program":"<id>","message":<JSON-RPC request>}}`. Held up to 25 seconds while nothing waits (the desktop gives up after 40). At most one request per answer, of at most 1 MiB. A request handed out is never handed out again |
| `POST /bridge/programs/reply` | `{"id":"<the request's id>","message":<JSON-RPC answer under the message's own id>}`, the message at most 1 MiB | any 2xx JSON object. Sent once |

* The desktop asks again at once, whether or not earlier requests are still running: a Server may have
  several handed out. It counts as connected only while it keeps asking (a gap of a minute means it
  is not); then an exchange fails without a receipt.
* Only JSON-RPC requests (with an `id`) go to the desktop. The Server answers notifications itself
  (202), has no stream for `GET` (405) and no session to end.
* `initialize` is answered from the one handshake the desktop made with the program (it asks for
  `2025-11-25` and declares no capabilities, so the program has no roots and asks for none); every
  other method goes to the program under an id of the desktop's own.
* Errors: `-32600` nothing reached the program (entry gone, program does not start, no request);
  `-32000` the outcome is unclear (the program ended or gave no answer within 120 seconds). An answer
  above 1 MiB becomes, for `tools/call`, a result with `isError` that says so, else `-32000`.
* `401`/`403` or any other refusal: the desktop asks again after up to 64 seconds (8 while the model of
  this computer is offered), after a `404` (a Server without programs) after five minutes.

A program runs with the person's rights, without a sandbox, with the folder of its command before
`PATH`, in the home folder; it starts with its first request and ends when its entry, the pairing or
the connection goes. Its `ping` is answered, its other requests are refused, its notifications stay on
the desktop, its error output goes to the connection's journal.

### Lumen on this computer

`lumen-service computer` (`src/computer.rs`) opens the window with the switch "Lumen may use this
computer", the switch for this computer's AI model (below) and the running commands
(`files/computer_dialog.py`); `computer off`, which disconnecting calls, turns both switches off. The
commands' switch is `lumen-server/computer.json` (0600), off unless the person turns it on, and counts only for
the pairing it was turned on for. Off, no request is run, and turning it off ends the running commands.

While it is on, the poll of the programs above asks even without programs and takes `"stop":["<job>"]`
from the answer (the person cancelled their task). After a successful service-manager query it also
carries `"computer":{"running":["<job>"]}`. If that query fails or cannot start, the poll omits
`computer`: the command state is unknown, so the Server must not treat it as a command ending. Programs
remain offered; the next poll tries the query again. Only a successful query can send `"running":[]`.
Until a query succeeds, the Server temporarily considers the computer unavailable without changing
the person's local switch.
After a `422` (a Server without it) it asks without `computer` for five minutes. A request
`{"id","computer":{"op","conversation",…}}` is answered once through `programs/reply`:

| `op` | Fields | `message` |
|---|---|---|
| `run` | `job` (32 hex), `command`, `wait` (seconds, at most 150) | the job's state; an existing `job` starts nothing |
| `status` | `job`, `offset` (bytes) or `null`, `wait` | `{"id","exit_code","running","output","offset","more"(,"earlier_bytes_not_shown","interrupted")}`, at most 12000 bytes of output |
| `status` with `job` `""` | | `{"processes":[{"id","command","exit_code","running"(,"interrupted")}],"older_not_shown"}`, this conversation's newest 30 |
| `stop` | `job` | `{"id","stopped","exit_code"}` |

A refusal is `{"error":"<a German sentence>"}`. Each command is its own transient systemd user service
`lumen-computer-<job>.service` (so it outlives the connection, can open windows and `pkexec` can ask
at the computer) that runs `lumen-service computer-job <folder>`: the person's login shell for her
`PATH` (with `~/.local/bin`, and the service's own folder last for `lumen-document`), then bash, in her home folder, without input. The folder
`$XDG_STATE_HOME/lumen/computer/<job>` keeps the command, its output and the runner's own receipt
`end.json`; nothing removes it. An exit code comes only from that receipt, and a stopped command or
a missing receipt is never `0`. A disk that cannot take the folder and one answer's worth of output
(full) does not stop the command: its folder is then `$XDG_RUNTIME_DIR/lumen/computer/<job>`, gone at
sign-out, and a mark in the state folder, where the disk takes one, keeps the job from a second start.
A window request to turn the switch on that cannot be saved answers with `"problem":"full"` or `"unsaved"`.

### The AI model of this computer

"Lumen may use this computer's AI model" (`src/model.rs`) is a switch of its own in the same window: sharing the
model allows no commands. It is `lumen-server/model.json` (0600, `{"server","device_id","enabled","address"}`), off
unless the person turns it on, and counts only for the pairing it was turned on for. The address is plain `http`
on this computer (`127.x`, `[::1]` or `localhost`, kept as `127.0.0.1`; a trailing `/v1` goes), by default
`http://127.0.0.1:11434`; written without scheme and port it gets `:11434`, as on the web. The Server never names a
host, a port or a path, and no redirect is followed. While the switch is on the window says whether `GET /v1/models`
there lists a model (`ok`, `empty`, `unreachable`), that the desktop holds no seat key (`no_key`), or that the Server
refused the offer (`refused`, noted in `model-refused.json` until a question with the key is taken again). No API key
is sent to the model program.

Lumen sends the requests to the program that answers at this address. It does not check which program that is: while
the AI program is not running, another one can answer there on a computer with further accounts or sandboxed
programs, and would then read the requests and write the answers.

While it is on, the poll above asks even without programs, with the seat key as its bearer and `"model":true`;
after it was turned off it says `"model":false` once. A Server that refuses that question (`401`, `403`, `422`) is
asked without `model` and with the device token for five minutes, commands and programs unchanged. The answer of
such a question may bring `{"request":{"id","model":{"call","body"}}}`:

| `call` | What the desktop does |
|---|---|
| `chat` | `POST <address>/v1/chat/completions` with the decoded `body` (base64) as `application/json` |
| `models` / `lmstudio` / `ollama` | `GET <address>/v1/models` / `/api/v1/models` / `/api/ps` |

The answer goes back through `programs/reply` under the same `id`, in parts
`{"n","status","type","retry_after","data","end","error"}`, all but `n` optional. `n` counts from 0; the first
part, sent before the model is asked, has nothing else. `status`, `type` and `retry_after` come once, `data`
(base64) holds at most 512 KiB, `end` closes a whole answer. `error` stands alone: `off` (the switch), `unreachable`
(no connection within 5 seconds, or a redirect), `broken` (an unknown call, or the answer broke off). One part is
under way at a time, over one connection: what has arrived at most every 250 ms, and after 5 seconds without
anything an empty one. A part that is not answered with 2xx within 20 seconds closes the connection to the model
(the Server may take one up to 15 seconds late while the run is busy), and so does turning the switch off while a
part waits; nothing is sent twice, and there is no limit for the answer as a whole. While a request runs, the
computer does not go to sleep by itself.

### Lumen Notes

The notebook core of the earlier `files/wissen_data.py`, once, in Rust (`src/notebook.rs`, with
`src/notebook/text.rs`, `python.rs` and `yaml.rs`). A notebook is a folder of Markdown notes; its
private state lies in the Lumen state folder (`store`, absolute): `lumen.sqlite3` (the rows
`knowledge/notebook`, `knowledge/identity` and `knowledge/imports`; the service opens an existing
store and creates no tables), `wissen-history/` (`library.sqlite` and `assets/`, the earlier bytes of
every changed or removed note), `wissen-drafts/` and the lock files `wissen.lock` (every write) and
`wissen-import.lock`. Every request carries `store` and `texts`; those on a notebook also `root`
(absolute; the binding expands `~`), `identity` (as an earlier `notes.open` answered it) and `create`.
Each runs on a thread of its own, so a long scan or a held lock delays no other request.

| Request | Answer |
|---|---|
| `notes.open` | `{"root":"/…","identity":["fsid:<n>",<inode>]}` (`[st_dev, st_ino]` where the file system has no ID) |
| `notes.activate` with `root` or none | `{"root":"/…"}`: the notebook, its old memories imported, remembered with its identity |
| `notes.read` / `notes.raw` / `notes.image` with `path` | the note `{"id","path","note_id","title","text","source","legacy","created","tags","links","hash","raw_size","_properties_source","_properties","modified"}` / `{"raw":"<base64>"}` |
| `notes.write` with `path`, `text`, `expected`, and `source`, `legacy`, `created`, `note_id` (null keeps the note's) | the note as written |
| `notes.create` with `title`, `text`, `source`, `legacy`, `folder`, `note_id` | the new note |
| `notes.create_collection` with `name` / `notes.remove` with `path`, `expected` | `{"name"}` / `{"key"}` (the history entry) |
| `notes.versions` with `path` or none / `notes.restore` with `key`, `expected` | `{"versions":[…]}`, newest first / the note |
| `notes.capture` with `title`, `text`, `source`, `memory` / `notes.memory_path` with `memory` | `{"path"}` |
| `notes.migrate` / `notes.scan` with `migrate` and `known` (`{path:[hash, repr(modified)]}`) | `{"changed"}` / `{"notes","folders","errors","limited","root","identity"}`, with `known` also `"unchanged"` (paths left out of `notes`) |
| `notes.context` with `paths` (one to eight), `query` | `{"notes":[…]}`, each text cut to the excerpt around the query |
| `notes.attach` with `size`, the PNG's bytes after the line | `{"path":"attachments/<uuid>.png"}` |
| `notes.replace` with `path`, `before`, `after` (base64) | `{}`: the move's raw rewrite, history included |
| `notes.stat` with `path`, `folder` / `notes.relative` with `path` | `{"stat":[st_dev, st_ino]\|null}` / `{}` |
| `notes.draft` with `root`, `path`, `text` (none reads), `expected` / `notes.clear_draft` | `{"draft":{…}\|null}` / `{}` |
| `notes.parse` with `path`, `raw` / `notes.excerpt` with `text`, `query`, `limit` (no store) | the note without `modified` / `{"text"}` |
| `notes.tags` / `notes.targets` / `notes.mask` / `notes.properties` with `text` (no store) | `{"tags":[…]}` / `{"targets":[{"title","anchor","start","level"}]}` / `{"mask":"…"}` / `{"properties":{name:{"kind","value"}}}` |
| `notes.identity` with `value` / `notes.add_tag` with `text`, `tag` / `notes.rename_tag` with `text`, `old`, `new`, `descendants` / `notes.set_property` with `text`, `name`, `kind`, `value`, `remove` (no store) | `{"tag"}` / `{"text"}` |

A refusal is `{"failed":"<text in the window's language>","kind":"value"|"unicode"|"os","errno":n|null,
"filename":"…"|null,"path_object":bool}`; the binding raises `ValueError`, `UnicodeError` or
`OSError(errno, strerror, filename)` (`Path(filename)` where Python named a `Path`), as the Python
core did. Files are written as Python wrote them, byte for byte: the header `<!-- lumen: {"source": …,
"legacy": …, "note_id": …, "created": …} -->` with `json.dumps`' spelling (`repr` of floats), the
UUID as `uuid.UUID` read it, a temporary `.lumen-<uuid>` (0600) synced and renamed over the note, the
folder synced; history rows and assets, drafts and settings rows likewise. Reading follows the
earlier rules: UTF-8 with an optional BOM (refusals with Python's `UnicodeDecodeError` text), one
MiB per note, no links, the folder's identity checked on every access, and for a scan 30000
entries, 10000 notes and 128 MiB. Titles, tags, links and front-matter properties are derived as the
earlier Python `notes_structure`, `note_tags` and `notes_properties` derived them; the front matter is
read by a statement-for-statement port of PyYAML 6's safe composer (`src/notebook/yaml.rs`). The editor
asks for the same derivations of its unsaved text (`notes.tags`, `notes.targets`, `notes.mask`,
`notes.properties`, `notes.identity`) and has its tag and property edits made here
(`src/notebook/edit.rs`): only the YAML value or `#tag` concerned changes. Positions (`start`, the mask)
count code points. A call on a note of 1 MiB takes about 10 to 18 ms, one on a short note 0.1 ms; the
views ask after a pause in typing (120 ms for the tags, 250 ms for the live preview).

Not as before: names that are no UTF-8 are skipped (a note counts as unreadable), a lone surrogate
in a header or quoted YAML scalar reads as U+FFFD, a header nested deeper than 50000 levels or front
matter deeper than 450 reads as invalid (Python raised `RecursionError` there), and there is no parse
cache (`notes-index-*.sqlite` of the earlier code is no longer read).

## Lifecycle

The binding starts the service in its own session with `ORT_DISABLE_TELEMETRY=1`. A caller that runs
in a systemd service unit (the server connection `lumen-server-connector.service`, a timer's job, the
top bar) starts it through `systemd-run --user --scope`, so the unit's end does not end the service
the views share; without a user manager to ask, it starts as before. Before its first
request to an installed program (path, inode, size and modification time) it compares the program's
SHA-256 with the `build` of the running service. When an update has replaced the program, it sends
`quit`, starts the new one and checks its `build`. A killed service leaves its socket behind; the
next request finds it refused and starts a new service. The service runs until it is told to quit or
the session's processes end. Waiting for requests costs no processor time.

## Engines

The service starts `opencode serve --hostname 127.0.0.1 --port 0` for a profile (the view's
environment, directory, options and a local-only model; the program and its database are chosen from
the view's own environment, also for the learning engine, whose profile has folders of its own) the
first time it is asked, reads the port
from its output (25 s), and reuses it while it answers its health check; a dead or hung engine is
replaced. The engine gets a random password, the view's environment without `OPENCODE`/`OPENCODE_PID`,
`OPENCODE_DB` by the earlier rule (the managed engine keeps away from a foreign schema and then keeps
`lumen-v1.db`; nothing is migrated), and `OPENCODE_CONFIG_CONTENT` with the paired server's MCP entry
and skills (`lumen-server/connection.json`, read without following links and only when private) and
the crate's plugin, written to `$XDG_RUNTIME_DIR/lumen/lumen-continuity.mjs`. For OpenCode 2 the plugin
is the `continuity` folder beside it, and the engine's context cap for Claude is switched off, so long
conversations keep their limit. Its OpenAI caps stay on. For the legacy engine the
file also has `src/lumen-long-runs.mjs`: the system text of the session's prompt for the steps the engine
takes under its own "Continue" message after compacting, and a context size of 128,000 tokens for a model
it knows none for (`limit.context` in the engine's configuration states a model's own). The binding
stamp stored in session metadata is the SHA-256 of the same text Python's `json.dumps` wrote.

Each engine leads its own process group and is sent TERM when the service ends, also when it is killed
(`PR_SET_PDEATHSIG`). The group is ended (TERM, five seconds, KILL) once no turn holds the engine
and nothing runs in it (no subagent or command, no session working): right after `engine.stop` or a
cancelled or failed turn, else after ten minutes of rest. A changed or broken server pairing ends it
whatever it runs, and so do `quit` (the answer comes first, so an update replaces the service at
once), TERM, INT or HUP, and a runtime folder or socket that is gone.

## Memory search

`memory.search` (also asked by the memory's operations on their threads) loads the model of `home` once `<home>/model/model.onnx`,
`<home>/model/tokenizer.json` and `<home>/runtime/libonnxruntime.so.1.30.0` match the three
checksums; another `home` or other checksums replace it. Ten minutes after the last question the model
is dropped and loads again with the next one. The memory (`src/recall.rs`) prepares the index rows and
their digests. The service fills in vectors only for rows it finds unchanged, scores only rows whose
revision and digest still match, and answers with the index state, the scores and up to twelve
excerpts. After an answer it goes on indexing in small steps for up to twenty seconds; a new request
comes first. Paths in the request are absolute: the service runs in `/`.

The model (`paraphrase-multilingual-MiniLM-L12-v2`, quantized ONNX) runs in Lumen's sentence encoder
(`native/sentence-encoder`), the same code the server uses: ONNX Runtime 1.30.0, loaded at run time
from the installation, and long notes split into overlapping windows of 126 tokens every 102 tokens.
`LUMEN_MEMORY_THREADS` (1 to 8, default 1) sets the runtime's threads for one window.

Measured with 200 short notes on one thread: the first answer after a cold start comes after about
0.8 s, all vectors are ready after 1.3 s, a question takes about 6 ms, and the service holds about
440 MB with the model loaded (about 285 MB of it the tokenizer), 5 MB before the first question and
21 MB once the model is dropped; the first question after that takes about 0.5 s. The vectors are
bit-identical with the earlier Python worker's on its 56 reference texts.

## Checks

```bash
python3 ../document-core/check-licenses.py .
cargo fmt --check
cargo clippy --locked --offline --release --all-targets -- -D warnings
cargo test --locked --offline --release
```

### Compaction with the pinned engine

Use an isolated Linux x86_64 test profile with loopback networking only. Point
`LUMEN_PROBE_ENGINE` at a separate copy of the pinned OpenCode 2.6.7 executable.
From `native/service`, run the opt-in test with output enabled.

```bash
cargo test --locked --offline --release --bin lumen-service -- --ignored --nocapture a_real_engine_goes_on_after_compacting_as_before
```

The test places the binary in a temporary profile and uses Desktop's normal
engine selection. Check that the log reports `Managed OpenCode 2.6.7`. The
loopback model reports high token usage to trigger compaction. Two concurrent
conversations each read a different file, resume from their own summary and
retain both answer parts when reopened. A third conversation finishes before
compaction and must produce no extra answer. The earlier OpenCode 1.18.34
comparison also requires `LUMEN_PROBE_SDK` pointing to its offline plugin package.

### Work that outlives a turn

The same call with `a_real_engine_keeps_what_outlives_a_turn` checks subagents, background commands,
Stop and an ended engine's left-over job records, `a_real_engine_reaches_background_work_wherever_it_runs`
the same across engines, and `a_real_engine_ends_only_what_is_a_conversations_own` with
`a_real_engine_spares_the_work_of_others` that one conversation ends no other's. The engine calls its job list experimental: run it
with every new engine version.

### Other checks

The memory's tests replay the recorded Python domain (`tests/memory-golden.json`, made by
`make_golden.py` of the R10 measurements, `measure/memory/`, from the memory modules of d0b9ea9d on the
Python notebook core of ee2046ca; `LUMEN_MEMORY_GOLDEN` names another corpus): answers and refusals,
server requests, the calls of the clock and the identifiers, Store rows, files with their modes,
history and index rows, byte for byte; and interruptions of a new memory, an edit, a migration and a
project copy, and edits during a search.
`files/test_lumen_service.py` runs the built program (`LUMEN_BIN_DIR`) in a private runtime folder;
`files/test_server_mcp_binding.py`, `test_assistant.py`, `test_setup.py`, `test_model_default.py`
and `test_persona.py` run the engine conversations through it against engine stand-ins (the
persona's account persona against a local HTTPS server); `files/test_server_artifact.py`,
`test_server_file_import.py` and `test_server_app_window.py` run the bridge through it against local
HTTPS servers. The tests of `src/bridge.rs` run against a local rustls server with throwaway CAs made
by `openssl`. `files/test_i18n.py` checks that every `tr("…")` of `src/` has its English value.
The notebook's tests compare it with the recorded Python core (`tests/notebook-golden.json`, made
by `make_golden.py` of the R10 measurements from `files/wissen_data.py` at `ee2046ca`;
`LUMEN_NOTEBOOK_GOLDEN` names a larger corpus): parse and encode results, refusals, written bytes,
modes, history and settings rows; and the editor's derivations and edits with the recorded Python
modules (`tests/editor-golden.json`, made by `make_editor_golden.py` from `files/note_tags.py`,
`notes_properties.py` and `notes_structure.py` at `2ee18980` with PyYAML 6.0.3, 1021 texts;
`LUMEN_EDITOR_GOLDEN` names a larger one: all 20221 texts of the fuzz corpus matched). `files/test_wissen.py`, `test_notes_*.py` and `test_memory*.py`
run the Notes and the memory through the service.

## Unsafe code

The crate denies `unsafe`; the notebook uses rustix for its directory-relative file operations. Only
`mod sys` in `src/main.rs` allows it, for `geteuid`, the
`SO_PEERCRED` query that std offers only unstably (`UnixStream::peer_cred`), `malloc_trim` and the
`prctl(PR_SET_PDEATHSIG)` that ties an engine to the service.

## Frozen sources

`vendor/` holds the sources the build uses; the build never reaches the network. Packages that are
never compiled on Linux (Windows, WebAssembly) keep only their `Cargo.toml` and an empty
`src/lib.rs`, so the lockfile still resolves while the sources stay small. Only freely usable
licences are accepted.

### Desktop runtime facts

A local conversation gets its resolved provider and model ID and the local memory preference for that turn. Account memory is reported when the server supplied a verified preference. Restricted project and proposal prompts retain their own formats.

The Desktop MCP tool `lumen_provider_limits` looks up the selected model in that turn's own engine through `engine.provider_limits`. The opaque reference expires when the turn ends. It returns advertised context, input and output token counts. If one of the last six messages in the same conversation contains an HTTP 429 for that model, Lumen can also report the recorded time and numeric request, token or retry limits. Current account quota and reset time remain unknown.

`lumen_desktop_info` reads the launch catalogue, UI settings paths, registered native tool permissions or the running installation's version and release notes. Task errors and events come from `lumen_task_get` after identifying a specific visible task.

The copy supervisor calls `transfer.claim_resume` under its existing lease. The service consumes the exact one-shot grant using a conditional SQLite update. The copy worker verifies the original destination, staged contents and source again before writing.
