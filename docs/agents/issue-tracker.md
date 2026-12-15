# Issue tracker: vib

This repo's tickets live in `~/code/core/tickets` (`Marty-W/tickets`) through `vib`, in team **VIB**, project **remarkable**, which `.vib.json` at the repo root names. The rules every repo shares are in `~/code/core/agents/docs/agents/tickets.md`: the `vib` commands, the Publishing rules, the Publishing levels and how a ticket closes, and the Wayfinding operations. Read it before any ticket work.

## Publishing level

This repo's publishing level: **commit and stop**. An agent commits on its branch, runs the checks and the verify skill, and never pushes or offers to.

**Done:** the checks and local verification pass. Once it holds, close the ticket with `vib finish VIB-n --report <file>`.
