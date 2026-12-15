# Issue tracker: Linear

Issues and specs live in Linear, team **VIB**, project **remarkable**, identifiers `VIB-<n>`. Reach Linear only through the `vib` CLI (`~/.local/bin/vib`, from `~/agents`); never hand-roll GraphQL. `vib --help` lists the commands and `vib <command> --help` gives each one's flags and effects; read it before a write you haven't made before. `.vib.json` at the repo root names the team and project. If `vib` reports `LINEAR_API_KEY` unset, stop and tell the user.

The project's **Start here** document (`vib docs project`) says what is ready, what waits on the user, and where specs and maps live.

## Publishing rules

A **spec** is one parent issue; its **tickets** are its sub-issues. Grabbable work is exactly the `ready-for-agent` set, so a parent carries the label only until it has children. `Type/*` is single-select: one type per issue.

- **Spec** (`to-spec` skill): resolve the argument's spec ID first, else a previously published spec ID in the conversation. Confirm `Type/Spec` with `vib show VIB-n --json`; an invalid or ambiguous ID needs clarification, not a new issue. For an existing spec, replace its body with `vib edit VIB-n < body.md` (add `--title "…"` if changed); state, labels, parent, relations and children stay unchanged. Only with no ID, create via `vib spec "…" < body.md`. End with `VIB-<n> [<title>](<url>) [state] labels: <labels>` as the last line, the URL from `vib show`.
- **Tickets** (`to-spec` skill, also its "tickets only" option): the parent is the spec identifier in the conversation or the argument. Given neither, create the parent first with `vib spec` (title from the plan, body = plan summary). Then `vib ticket` per ticket, blockers first, passing `--blocked-by` for each blocking edge. The body starts at `## What to build`. The parent stays open until its last child closes; whoever closes that child closes the parent (see Publishing level). Tickets under a wayfinder map follow its Build tickets operation below.
- **Raw intake** (anything not produced by a skill): `vib intake`. `/triage` drains it; a duplicate gets `vib relate A B --type duplicate`, and an intake that belongs on a map becomes a `vib ticket` under the map before the intake is canceled with a pointer comment.

## Publishing level

This repo's publishing level: **commit and stop**. An agent takes its work exactly as far as this level's row says and does not ask about the steps past it.

| Level | The agent | Done when |
| --- | --- | --- |
| commit and stop | commits on its branch and runs the checks and the verify skill; it never pushes and never offers to | the checks and local verification pass |
| opens the PR | also pushes its branch, opens the PR without asking and watches CI | CI is green |
| all the way | also merges, deploys and checks the live app | the live app is checked |
| push to main | lands its commits on main and pushes main | the push succeeds |
| land on main | lands its commits on main; the repo has no remote, so nothing is pushed | the commits are on main |

**Done:** the checks and local verification pass. Once it holds, the agent closes the ticket without asking: `vib finish VIB-n --report <file>`. Whoever closes the last open child of a parent closes the parent too: `vib done VIB-parent` once `vib show VIB-parent` lists every child Done or Canceled. A wayfinder map is the exception: only its coordinator closes it, once it is finished (Close the map below).

## What goes to Linear

Durable state only: the claim (`vib claim`), one resolution comment per ticket (the `vib finish` report), links (`vib link`), and state changes. Progress notes, questions, what waits on the user and the next ticket go to the user in the session, not into Linear comments.

## When a skill says "publish to the issue tracker" or "fetch the relevant ticket"

Publish per the rules above; fetch with `vib show VIB-<n>` (comments and relations included).

## Wayfinding operations

Used by the `wayfinder` and `coordinate` skills. The **map** is one issue labelled `wayfinder/map`, its body laid out as the wayfinder skill says; tickets are its **sub-issues**. Only the map's coordinator writes it: it creates, resolves and cancels tickets, wires blocking edges and edits the body. Lanes only report to it.

- **Map**: `vib intake "title" < body.md`, then `vib label VIB-n +wayfinder/map` and `vib todo VIB-n`.
- **Map read**: a session working one ticket reads `vib show <map> --map-summary`, not the full `vib show <map>`. When Decisions so far outgrows it, move the older pointers into `vib doc <map> "Decisions so far: archive"` and leave one line pointing at the document.
- **Child ticket**: `vib ticket <map> "title" --type Research|Prototype|Grilling|Task`. It is born `ready-for-agent` (AFK); mark a HITL ticket at once with `vib label VIB-n -ready-for-agent +ready-for-human`.
- **Setup ticket**: charting makes the Grilling ticket "Destination and ground rules" as a child ticket to hold the charting decisions, and closes it with Resolve; done when Decisions so far points at it.
- **Build tickets**: Task tickets on the map. A batch that needs the user's approval round goes through `to-spec`'s tickets-only mode with the map as the parent: no `vib spec`, each ticket a `vib ticket <map> …`, and the spec text on the map as `vib doc <map> "Spec: <title>" < spec.md`.
- **Blocking**: `vib block VIB-a VIB-b` or `--blocked-by` at creation. A ticket is unblocked when every blocker is Done or Canceled; use blocking edges, not sort order, for a required build order.
- **Frontier**: `vib children <map>` lists each child with its open blockers and assignee; the frontier is the children in Todo with no open blocker and no assignee.
- **Claim**: `vib claim VIB-n`, the first write on a ticket; on a map the coordinator makes it when it starts the ticket's lane.
- **Type/Task**: a `Type/Task` ticket's build lane runs the implement playbook: `todo start` with `name=implement`, `task=VIB-n`. Research, Prototype and Grilling tickets keep their own flow.
- **Resolve**: put the answer under `## Report` in a scratch report file, then `vib finish VIB-n --report <file>`: resolution comment, Done, and the map's Decisions-so-far pointer in one call. Never hand-edit the map body for the pointer. A Research ticket adds `--findings <findings file>`, which attaches the findings as the document "Research findings: <ticket title>" and links it from the comment.
- **Link**: `vib link VIB-n <url> "<title>"` attaches a finding or asset to a ticket.
- **Rule out of scope**: `vib cancel VIB-n`, never `vib finish`, which would add a Decisions-so-far pointer.
- **Close the map**: `vib done <map>`, only once it is finished: no child open and nothing under Not yet specified. Closing its last open child while fog remains leaves the map open.
