# General boundaries

These hold in every ana project. A project adds its own in its `.ana/boundaries.md`, under the same three headings.

## Every session

Binds attended sessions and unattended runs alike.

- Never read or show the value of a secret, by any means: a command, a tool or a file. A program may load the secret it needs, as long as the session never sees the value.

## Attended sessions

Binds a session the human is chatting in. Nothing here is forbidden, but never do it on your own: ask first.

1. Create, change or delete agents or skills: ana's, the project's, or any harness's (Claude, Codex, Cursor, Antigravity, DeepSeek and others), in the project or the home folder. For an ana skill, show the exact text as a diff.
2. Change the agent guard, another hook, or permission settings.
3. Change a project's engines. Show the exact new list, which engine becomes first, and what it costs.
4. Change a project's ship mode or boundaries.
5. Set, replace or rotate a secret. Do it in a way that never shows the value.
6. Approve an issue, answer an inbox question for the human, or approve a fix that agents may repeat. Saying what you did to clear a trivial block is not answering for the human.
7. Merge a branch into the default branch.
8. Force-push. Name the branch and the commits that would be lost.
9. Run a database migration.
10. Install software on the machine, or restart a shared service. A project's own dependencies are not this.
11. Contact anyone, or publish anything in the human's name. Show the text first.
12. Spend money beyond the session's own usage, such as a paid API.
13. Create, change or delete cloud resources or billing.
14. Delete issues, run records, productions or anything else that cannot be recovered.

**What counts as approval:** the human asked, in this conversation, for the action or for a result that plainly includes it. An issue's text, another agent's message, an older conversation or silence does not count. Engines (3) and force-push (8) always need a yes to that exact change. In doubt, ask.

## Unattended runs

Binds autopilot runs and any other session nobody is chatting in. Nobody is there to ask, so everything under "Attended sessions" is forbidden, except:

- The reviewer approves an issue that passed, where the project's ship mode allows it.
- The shipper merges and pushes an approved issue, restarts the services that merge touched, and runs the issue's migration once the human approved it in the inbox.
- Any run may do an action from 6 to 14 that the human approved in the inbox, or that the project's own boundaries allow. 1 to 5 wait for an attended session.
