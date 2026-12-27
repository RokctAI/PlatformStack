# The server makes its own room

Ray, 27 December 2026: "You might not be there when server fill up". So nobody has to look, no person and no Claude.

## What happens by itself

| The disk is | The server |
|---|---|
| under 75 % full | nothing |
| 75 % full | sends one email: how full, how fast it grows, what takes the room |
| 85 % full | makes room until it is under 75 %, cheapest and safest first, and emails what it did |
| 85 % and nothing more can go | emails every day that it needs a larger disk |

In turn: leftovers of building, images nobody uses (never the previous hub's, the way back) and long logs, then the oldest photos and files, to cold storage. It never
deletes a business's data, a database, a backup, a volume or a container. It looks every ten minutes (`rokct-room.timer`).

## Settings, in Occultation `production.env`

They take effect with the next update. To undo one, give it its old value: a line that is taken out keeps its last value.

| Name | When empty | |
|---|---|---|
| `ROOM` | `on` | `warn`: only emails. `off`: nothing at all |
| `ROOM_WARN_PERCENT`, `ROOM_ACT_PERCENT`, `ROOM_DOWN_TO_PERCENT` | 75, 85, 75 | the levels |
| `COLD_ENDPOINT`, `COLD_BUCKET`, `COLD_ACCESS_KEY`, `COLD_SECRET_KEY` | cold storage doesn't run | the bucket; a key for this one bucket only |
| `COLD_REGION` | `auto` | right for Cloudflare R2; others name theirs |
| `COLD_MOVE` | `no` | `yes`: old photos and files may move. **Ray's own yes first** |
| `COLD_AGE_DAYS`, `COLD_MIN_KB` | 180, 32 | only files older and larger than this |

## Cold storage

`cold.py` says how it works. In short: a file is locked with a key of its own, copied to the bucket, fetched back, opened and
compared, and only then taken off the disk. A marker stays in its place and holds the key. An old photo then opens a moment
later than a new one. When the bucket doesn't answer, it is "not available just now", never gone.

- **A bucket, not GitHub.** Single old photos are read while somebody scrolls. GitHub allows a token 5,000 calls an hour, which the
  whole platform shares, may throttle or suspend an account that uses it to serve files, and holds all our code on that account.
- **Backups.** The nightly copy holds the file or its marker, so a server that is put back reads on. With files in the bucket the
  copy gets smaller too; GitHub refuses a push over 2 GB.
- **Deleting** a file, a chat, an account or a business erases its objects too, within minutes, and nobody can open them from the
  first moment. A nightly copy from before still holds the marker until it is replaced, but the object is gone.
- **A copy of a business's data** holds its old files as well, or isn't made.
- **What stays:** messages (tiny beside the rest), public pictures, the folders Sticks work in, files over 32 MB.

On the server: `docker exec rokct-cold python3 /room/cold.py count`, `check`, `try`, and the way back, everything home again:
`COLD_MOVE=no`, then `docker exec rokct-cold python3 /room/cold.py back --apply`. Do that too before the engine's content keys are
changed by hand, before another bucket is set, and before the hub or the engine go back to a version from before this.
