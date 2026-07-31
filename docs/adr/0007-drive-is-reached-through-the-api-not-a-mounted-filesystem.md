# Drive is reached through the API, not a mounted filesystem

Google Drive is accessed through its API. It is never treated as a mounted
filesystem, which is how the current system reaches it via Drive File
Stream.

## Why

This is partly forced — a hosted service has no File Stream mount — but it
is also the fix for the system's worst performance problem, and it would be
the right decision even if the mount were available.

Treating Drive as a filesystem means every question about state costs a
syscall, and over File Stream a syscall can be a network round trip.
Answering "what is the state of this project?" walked each joint's output
folder, at roughly two stat calls per file, plus a full read of each
joint's extraction JSON. That is O(number of joints) round trips before
anything is displayed, which is why loading a project stalled for minutes.

Measured on a local SSD, on 228 files, the walk pattern in use
(`rglob` + `is_file()` + `stat()`) took 11.6 ms against 3.0 ms for the
equivalent `os.scandir` — and that ratio is against syscalls costing
microseconds. Over File Stream the same ratio applies to operations costing
milliseconds each.

Switching the walk to `scandir` was available and would have helped, but it
treats the symptom. A single Drive API listing returns metadata for
hundreds of files in one request, which removes the O(N) round trips
rather than making each one cheaper.

## Consequences

Drive access now needs OAuth credentials and quota management, and the API
has rate limits that a filesystem does not — bulk operations must be
batched and backed off rather than issued freely.

File modification times and IDs come from Drive rather than the local
filesystem, and Drive's file IDs are stable across renames, which makes
detecting a genuinely changed photo more reliable than path-and-mtime
comparison ever was.
