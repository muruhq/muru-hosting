# The hub's API

The hub has an HTTP API that speaks JSON, beneath `/api/v1/`. The
command line tool is a client of it, and anything the tool does can be
done with a request.

## Its description

The hub serves a description of its own API, as an OpenAPI document, at
the API's root. It needs no token:

```console
$ curl http://127.0.0.1:7080/api/v1/
```

The description lists every call, with what it takes and what it
answers, for the version of the hub that serves it.

## Tokens

Every other call carries a token as a bearer token:

```console
$ curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:7080/api/v1/whoami
```

- A personal token acts for the person who made it, on the hub's account
  page or with `muructl hosting login`. It may be made to reach some
  sites only, or to read only, and never does more than its person may.

- A deploy token belongs to one site, and is made on the site's Tokens
  page. It says what it is, uploads a deploy to that site, follows the
  deploy and reads the log of the release the deploy made. Every other
  call refuses it.

## Answers

An action answers with the sentence a page would show for it:

```json
{"message": "Traffic is going back to release r4."}
```

A request that is refused answers with a word for a program and a
sentence for a person:

```json
{"error": {"code": "forbidden", "message": "You may look at this site but not change it."}}
```

| Status | Code | Means |
| --- | --- | --- |
| 400 | `refused` | What was given is wrong, or the site's daemon said no |
| 401 | `unauthenticated` | No token that works was given |
| 403 | `forbidden` | The token's holder may not do that |
| 404 | `not-found` | No such site, as far as the token's holder may see |
| 405 | `method-not-allowed` | The call takes another method, named in `Allow` |
| 502 | `site-unreachable` | The site's daemon did not answer |

A site's releases, rollouts, commands, runs and events are given as
Muru's admin API gives them, in the JSON form of its messages, so a
64-bit number is text.

## Streams

A deploy's steps, a site's log and events, and what a command run
writes are each offered as Server-Sent Events as well as a plain read.
A hub that cannot stream answers 501 for a stream, and the plain read
gives the same.

## A preview

`POST /api/v1/sites/OWNER/NAME/preview` answers with links and a header
that let whoever holds them see a release. The answer is a secret:
treat it as a password for the release, and keep it in no log.
