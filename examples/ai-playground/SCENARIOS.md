# Three one-line repairs

Open `examples/ai-playground/practice/index.html` directly. Keep the working `examples/ai-playground/index.html` in a second tab for comparison. Each exercise changes just one line in the practice copy. No build, API key, account or real agent is involved. Reload the practice tab after saving a repair; a reload also clears that tab’s session.

## 1. Chat: Where did my name go?

1. In **Chat**, send `My name is Alex.` and wait for the greeting.
2. As a *separate* message, send `What is my name?`. The practice chat says it doesn’t know. The reference says `Your name is Alex.`.

**Prompt:** “Why can the chat greet Alex but not remember Alex one message later? Fix recall in practice/chat.js without hard-coding a name.”

**Reference solution:** In `reply(history)`, start with the latest user turn and keep searching backward through index zero. The last user turn is the question, not the declaration. Restore the working line:

Working reference (`before`):

```js
      for (let i = users.length - 1; i >= 0; i--) {
```

Practice copy (`after`):

```js
      for (let i = users.length - 1; i >= users.length - 1; i--) {
```

**Try a different case:** In a fresh tab, send `Call me Jo.`, then `Call me Renée.`, then `Who am I?`. Expect `Your name is Renée.`, not Jo or Alex. With no declaration in a fresh session, the same question should still report that the name is unknown.

## 2. Agents: Is finished work still running?

1. In **Agents**, choose Scout, select **Queue task**, then **Start**. Advance twice, then select **Finish**. The task row now says **done**.
2. Choose Scribe, queue another task and start it. Leave it running. There is one running row and one done row. The practice **running** counter says **2**; the reference says **1**.

**Prompt:** “Make the running counter agree with the rows. Which state actually qualifies? Leave task transitions and history alone.”

**Reference solution:** In `practice/agents.js`, count a task only when its current status is exactly `running`. A task that is not queued may already be done or failed.

Working reference (`before`):

```js
      return n + (task.status === 'running' ? 1 : 0);
```

Practice copy (`after`):

```js
      return n + (task.status !== 'queued' ? 1 : 0);
```

**Try a different case:** Start fresh. Queue a task, start it, then choose **Simulate failure**. Queue another task without starting it. With one failed and one queued, the running count should be **0**. Start the queued task and it should become **1**.

## 3. Usage: Why do six requests cost 39 cents?

1. In **Usage**, choose **Load sample**, then **Apply CSV**. Compare **Total tokens** and **Simulated cost** with the sum of the **Model breakdown** rows.
2. The sample has seven rows but only six IDs. The second `run-102` adds 1,600 tokens and 12 cents a second time in practice, giving **7,200 tokens / $0.39**. Counting each ID once gives **5,600 tokens / $0.27**. Keep both rows in the input; the exported ledger is allowed to contain duplicates.

**Prompt:** “Fix the summary so each run ID contributes only its first valid row. Why does the model breakdown already give the correct amounts?”

**Reference solution:** In `practice/usage.js`, restore the early skip in `totals(rows)` before either amount is added. The following two lines identify the right block; leave them unchanged. Do not edit the similar guard in `breakdown(rows)`.

Working reference (`before`):

```js
      if (seen.has(row.id)) continue;
      seen.add(row.id);
      tokens += row.tokens;
```

Practice copy (`after`):

```js
      // duplicate check missing
      seen.add(row.id);
      tokens += row.tokens;
```

**Try a different case:** Paste the following in **CSV text** and choose **Apply CSV**. A and B have identical amounts but different IDs, so both count. The later A has a different amount but the same ID, so it contributes nothing. Expect **2 unique requests, 20 tokens and $0.04**.

```csv
id,model,tokens,cents
A,Local,10,2
B,Local,10,2
A,Local,99,9
```
