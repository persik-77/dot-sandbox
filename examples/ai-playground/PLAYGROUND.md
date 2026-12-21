# AI Playground: find three bugs in a browser tab

The practice copy has three deliberately broken lines, one each in Chat, Agents and Usage. The reference copy works. Both simulate everything locally: the chat follows rules, you move the tasks yourself, and the costs come from sample data. No build, server, account or API key is needed.

## Open the two copies

1. [Download the main branch](https://github.com/persik-77/dot-sandbox/archive/refs/heads/main.zip) and unzip it, or use an existing checkout of `main`. The 0.7.4 release does not include them.
2. In `examples/ai-playground/`, open [practice/index.html](practice/index.html) directly in a browser with JavaScript enabled. Keep its scripts and styles in their original folders. Open the working [index.html](index.html) in a second tab.
3. Repeat each exercise in both tabs. Each tab keeps its own session. To start over, reload that tab or choose **Reset demo** → **Reset all tools**. Either clears all three tools in that tab.

## Chat: what happened to Alex?

1. Select **Chat**. Send `My name is Alex.` and wait for the greeting.
2. As a *second* message, send `What is my name?` Don't put both sentences in one message or reload between them.
3. Practice says it doesn't know your name. The reference says `Your name is Alex.`

**Repair prompt:** In the practice copy's `chat.js`, make `reply` look back through user messages for the most recent name. After the fix, send `Call me Jo.` followed by the same question. The answer should now be `Your name is Jo.`

## Agents: is a finished task still running?

1. Select **Agents** in a fresh session. Choose **Scout** and click **Queue task**. On its row click **Start**, **Advance** twice, then **Finish**. The row now reads `done`.
2. Choose **Scribe**, click **Queue task**, then **Start** on the new row. Leave this task running.
3. Compare the two row labels with the `running` counter above the roster. With one `done` and one `running`, practice counts **2** running; the reference counts **1**.

**Repair prompt:** In the practice copy's `agents.js`, fix `active` so it counts only running tasks. Keep the queue and history intact. Then click **Simulate failure** on Scribe's row: with one done and one failed, the running counter should be **0**.

## Usage: which row explains the difference?

1. Select **Usage**. Click **Load sample**, then **Apply CSV**. Loading alone fills the editor; applying replaces the ledger. You can also choose [sample.csv](sample.csv) with **Open local CSV into editor** and then click **Apply CSV**.
2. Find the two rows for `run-102`: each records **1,600 tokens** and **12 cents**. There are seven data rows but only six request IDs. Compare **Total tokens** and **Simulated cost** in the two tabs.
3. Practice shows **7,200 tokens / $0.39**. Counting only the first row for each ID gives **5,600 tokens / $0.27**, the reference result. The entire difference is one extra `run-102`.

**Repair prompt:** In the practice copy's `usage.js`, fix `totals` so a repeated request ID doesn't add tokens or cents again. Keep both rows in the source CSV. As a check, change *only* the second `run-102` ID in the editor to the unused `run-107` and apply it: seven distinct IDs should now total **7,200 tokens / $0.39**.

## Compare a repair

Pause before the [hints and reference solutions](SCENARIOS.md) if you want to solve a case yourself. Change only the relevant practice file, reload the practice tab and replay the same steps; leave the reference and sample data files untouched. The repair prompts are for a person or a separately connected coding assistant, not the playground's rule-based chat.

To try the same workflow on your own code, skip the playground and follow [Use your own project](../../README.md#use-your-own-project). To involve Dot, follow [Connect Dot and run the task](../../README.md#connect-dot-and-run-the-task) for the prepared copy. Opening either HTML file does not create that connection.
