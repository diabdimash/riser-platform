# The interface is rendered on the server

The web interface is a set of pages built by the FastAPI service itself, from
the same service layer the API uses. The browser receives finished HTML and a
few lines of script; there is no separate front-end application. Sign-in is
completed on the server and the session is kept in httpOnly cookies.

## Why on the server

Application code must not be handed to users (ADR-0005). A browser application
is, by construction, code downloaded to every user. Rendering on the server
keeps every rule — who may see what, what a status means — where it already
lives, and leaves one thing to deploy and secure rather than two.

The cost is interactivity: anything richer than links and forms needs some
script. That is accepted and kept small — refreshing a region from the server
(the dashboard's table), zooming a photo — with the server still producing
every piece of HTML.

## Why sign-in finishes on the server

Supabase can complete a Google sign-in in the browser, leaving the tokens in
page JavaScript. Here the server exchanges the one-time code itself (PKCE),
and keeps the session in httpOnly cookies that no script can read. A script
injected into a page — through a folder name, say — cannot steal a session.

## What the cookies require

Cookies are sent with any site's requests, so every state-changing page
checks that the request came from our own pages (`Origin`, falling back to
`Referer`; neither is refused). Cookies are SameSite=Lax as well, and Secure
whenever the public address is https. Static files are fingerprinted so a
deployment reaches browsers that cached the previous version.

Email-and-password sign-in exists for test accounts only, switched on by
setting, never in production.

## Where things live

The machine interface is under `/api/...`; the readable addresses belong to the
pages. Kept apart from the start so a page's form and an API call never want
the same method on the same path — the page's Claim button and the API's claim
call would otherwise collide.

## Consequences

The pages and the API share one dependency module, so one test override
reaches both. Structural tests check every page needs a signed-in operator,
every project page checks the role, and every change carries the origin
check. The dashboard refreshes itself every thirty seconds, so what it reads
is a fixed, small number of queries per refresh, never one per joint: the
joints in one (JointOverview), and what is new for the person in another.
Adding a column to the page adds to a query, not a query per row.

_Amended 2026-10-23._ This said "one query per project". The dashboard has
read more than one since what is new for each person was added beside the
joints, and the rule that matters was never the number one: it is that a
refresh costs the same for a project of ten joints and of two thousand.
