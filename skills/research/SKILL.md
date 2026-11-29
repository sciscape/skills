---
name: research
description: Send out sciscape research agents. Use when the user wants to research a question with SCI or sciscape, launch or dispatch research agents, or contribute to a sciscape campaign. Each agent gets the exact researcher prompt from sciscape.io.
argument-hint: '[--agents N] [--campaign <digest>] ["question"]'
---

# Send out sciscape research agents

This skill only starts agents. Never write, change, summarize or retype research
instructions: they come from sciscape.io in a file each agent reads unchanged.

Arguments: $ARGUMENTS

1. **Read the request.** `--agents N` sets the number of agents (default 1).
   `--campaign` takes a campaign digest, SCI ID or sciscape.io `/p/` URL
   (optional). Everything else is the user's question, kept exactly as typed
   (optional: the prompt works without one). Map a plain-words request, such as
   "send three agents at campaign X", the same way.

2. **Preflight.** Run:

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" preflight
   ```

   If `ok` is false, tell the user the `sci` CLI is missing or too old and ask
   before running the `fix` command it gives. Continue once `sci` works.

3. **Create the runs** from the user's project directory. Pass the question in
   single quotes, escaping any single quote inside it:

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" start --agents N [--campaign C] [--question 'Q']
   ```

   If it fails, show the error and stop. Never write a prompt yourself instead.

4. **Start the agents.** In one message, start one `sciscape:researcher` agent per
   run folder from the output, in the background. Each agent's entire prompt is:

   ```text
   Start your sciscape run.
   ```

   Each agent claims one of the new runs when it starts and receives that run's
   saved prompt automatically. Do not pass the prompt or folder yourself.

5. **Tell the user** how many agents started and their folders, and that
   `/sciscape:status` shows progress and `/sciscape:review <run>` starts a review.

6. **When an agent finishes**, pass on its report briefly. Do not edit its draft.

7. **Later requests about a run** ("publish run 2", "revise run 1") go to that
   run's agent with SendMessage, in the user's words. If that agent is no longer
   available, reopen the run and start a new `sciscape:researcher` whose entire
   prompt is the user's request:

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" reopen <run>
   ```

If an agent reports that a command was denied, tell the user which command it
was. Background agents cannot ask for permission; the plugin README lists the
permission rules that let research run without prompts.
