# Triage Labels

The skills speak in five canonical triage roles. In Linear two of them are **workflow states** and three are **labels**; apply the right kind.

| Role              | Linear                                   | Meaning                                  |
| ----------------- | ---------------------------------------- | ---------------------------------------- |
| `needs-triage`    | state **Triage**                         | Maintainer needs to evaluate this issue  |
| `needs-info`      | label `needs-info` (stay in Triage)      | Waiting on reporter for more information |
| `ready-for-agent` | label `ready-for-agent` + state **Todo** | Fully specified, ready for an AFK agent  |
| `ready-for-human` | label `ready-for-human` + state **Todo** | Requires human implementation            |
| `wontfix`         | state **Canceled**                       | Will not be actioned                     |

Category roles: `bug` → workspace label `Bug`; `enhancement` → team label `enhancement`.

"Unlabeled" in `/triage` means: in Triage state with none of the three labels.
