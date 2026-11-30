---
name: research
description: Send out sciscape research agents. Use when the user wants to research a question with SCI or sciscape, launch or dispatch research agents, or contribute to a sciscape campaign. Each agent gets the exact researcher prompt from sciscape.io.
argument-hint: '[--agents N] [--campaign <digest>] [question]'
allowed-tools:
  - Bash(pwd)
---

# Send out sciscape research agents

This skill only starts agents. Never write, change, summarize or retype research
instructions: they come from sciscape.io, and each agent receives them unchanged.

Arguments: $ARGUMENTS

Project folder: !`pwd`

Run every command below with `--root "<project folder>/sci-runs"`, using the
project folder above, so runs are found wherever the shell has moved.

1. **Read the request.** `--agents N` sets the number of agents (default 1).
   `--campaign` takes a campaign digest (at least its first 12 characters), SCI ID
   or sciscape.io `/p/` URL (optional). Everything else is the user's question
   (optional: the prompt works without one), without any quote marks around it.
   Map a plain-words request, such as "send three agents at campaign X", the same way.

2. **Preflight.** Run:

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" preflight
   ```

   If `ok` is false, tell the user the `problem`. If there is a `fix` command, ask
   before running it, then follow any `after_fix` note and run preflight again. If
   there is only `help`, pass it on. If the user declines, or sci still does not
   work, stop.

   **Signing key.** If `signing_key.found` is true, agents use it automatically:
   don't ask about it. If false, say no key is set up and offer to create one
   here, since background agents can't get approval to run `sci keygen`. If they
   agree, run it and pass on its output; account and hosting come at publish time.
   If they decline, continue: the agents will ask.

3. **Create the runs.** Pass the question through a quoted heredoc so the shell
   never interprets it. Leave out `--question-file -` and the heredoc when there is
   no question:

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" start --root "<project folder>/sci-runs" --agents N [--campaign C] --question-file - <<'SCISCAPE_QUESTION'
   <the question, exactly as the user wrote it>
   SCISCAPE_QUESTION
   ```

   If it fails, show the error and stop. Never write a prompt yourself instead.

4. **Start the agents.** In one message, start one `sci:researcher` agent per
   run in the output, each in the background. Each agent's entire prompt is:

   ```text
   Start your sciscape run.
   ```

   Each agent claims one of the new runs when it starts and receives that run's
   saved prompt automatically. Do not pass the prompt or folder yourself.

5. **Tell the user** how many agents started and the runs folder, and that
   `/sci:status` shows progress and `/sci:review <run>` starts a review.

6. **When an agent reports back**, pass on what it says. The sciscape prompt has
   agents ask the user things along the way, such as their signing key or
   publishing identity, which question to work on if none was given, and
   confirmation before publishing, so an agent may stop with a question. Relay it
   in the agent's words. If several agents ask the same thing, ask the user once
   and send the answer to each of them with SendMessage. Every message starts with
   the agent's run folder: remember which agent has which run. Do not edit drafts.

7. **Later requests about a run** ("publish run 2", "revise run 1"):
   - If continuing needs commands that ask for the user's approval, such as
     creating a signing key, linking an account, signing, hosting or submitting,
     the work must run where permission prompts can reach the user. Reopen the run
     and start a new `sci:researcher` in the foreground, not the background, whose
     entire prompt is the user's request. Do the same when an agent reports that
     such a command was denied.
   - Otherwise send it to that run's agent with SendMessage, in the user's words. If
     you don't know which agent has the run, or it is no longer available, reopen the
     run and start a new background `sci:researcher` whose entire prompt is the
     user's request.

   Reopen with:

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sciscape.py" reopen <run> --root "<project folder>/sci-runs"
   ```

   Start the new agent right after reopening, before reopening anything else.

If an agent reports that a command was denied, tell the user which command it
was. The plugin approves routine research calls itself (hooks/allow_research.py);
everything else asks the user.
