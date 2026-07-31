# How vision requests are shaped and scheduled

Three decisions about calling the vision model. They are recorded together
because they share one motivation: the vision API costs more than the hosting
does past roughly a thousand photos a month, so how a request is shaped is an
architectural concern rather than a detail.

## The prompt goes before the image, in the system block

Prompt caching is a **prefix match**: any change invalidates everything after
it. The per-model vision prompt is fixed and large — measured at 12,343
characters for HMF and 15,012 for FT-H, roughly 3,100–3,800 tokens sent
identically on every call. The image changes with every photo.

So the prompt is placed in the `system` block, which renders before `messages`,
and marked with `cache_control`. Cached reads cost about a tenth of the base
input rate.

The original code did the opposite — image first, prompt second, both inside a
single user message — which made the prompt impossible to cache no matter what
markers were added, because it sat behind content that changed every request.

**Do not "tidy" the prompt back next to the image.** Keeping the two together
reads as more coherent and silently costs full price on the largest fixed part
of every request.

## Unattended work goes through the Batch API

Scheduled processing uses the Batch API, which is half price and is intended
for work that is not latency-sensitive. Unattended overnight extraction is
exactly that: nobody is waiting, and the results are reviewed the next morning
(ADR-0009).

Interactive work — an operator asking for a photo to be re-extracted while
watching — stays on the normal endpoint, where a batch's up-to-24-hour
turnaround would be unacceptable. The two paths differ deliberately.

Together with caching, this is roughly a threefold reduction in cost per photo
with no effect on the output.

## The vision model is named explicitly and reviewed

The model is configuration, and it goes stale silently: the version carried into
this design had been pinned long enough to be superseded by a newer model at
*identical* pricing, so the pin was costing capability for nothing.

Two things follow. The configured model is reviewed when a new one ships rather
than left indefinitely. And `max_tokens` is treated as belonging to the model
rather than as a constant — newer models think by default, and the token limit
covers reasoning *and* the response together, so a limit sized for a
non-thinking model truncates output mid-answer.

## Consequences

Image tokens dominate what remains — a photo at the current resolution cap costs
more than the prompt does — so resolution is the largest remaining lever.
It is deliberately not pulled: the cap was chosen for lane-shift accuracy, the
failure it prevents is a finding attributed to the wrong component, and that is
worth more than the tokens. Any change there needs accuracy evidence, not a
cost argument.
