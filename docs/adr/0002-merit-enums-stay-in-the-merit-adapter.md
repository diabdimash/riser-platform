# Merit's enums stay in the Merit adapter

`RISER_TYPE_FOR_MODEL` — the mapping from our riser models onto Merit's
`riserType` enum values — lives in `lib/merit/payload.py`, not on
`RiserModel`. Translating our vocabulary into another system's encoding is
the adapter's job; the domain core stays ignorant that Merit exists.

## Consequences

Registering a new riser model is therefore *not* a single edit, even
though `RiserModel` was introduced to make model registration
one-place. A model that is uploaded to Merit needs its enum entry too.
A future reader will reasonably ask why the front door doesn't own that
last piece — this is the answer.

The trade is accepted because the alternative is worse: hanging an
external vendor's enum values on the domain object couples the core to an
integration it otherwise knows nothing about, and a second external
system would hang its encoding there too. The missing entry also fails
loudly, with a message naming the supported models, so it cannot be
silently skipped.
