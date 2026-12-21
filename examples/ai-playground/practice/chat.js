(function () {
  'use strict';

  let turns = [];
  let draft = '';

  const prompts = ['My name is Alex.', "What's my name?", 'How does this work?'];
  const help = 'Try two turns: first say “My name is Alex.” Then ask “What’s my name?” Give me a different name to see which one I keep.';

  function declaredName(content) {
    // Read declarations, never assistant guesses. Keep capitalization and accents.
    const declaration = /(?:^|[.!;,\n]\s*)\s*(?:my\s+name\s+is|call\s+me)\s+([\p{L}\p{M}]+(?:[-'’\u2010\u2011][\p{L}\p{M}]+)*(?:[ \t]+[\p{L}\p{M}]+(?:[-'’\u2010\u2011][\p{L}\p{M}]+)*){0,5})[ \t]*(?=[.!;,\n]|$)/giu;
    let last = '';
    for (const match of content.matchAll(declaration)) {
      last = match[1].replace(/[ \t]+/g, ' ');
    }
    return last;
  }

  function reply(history) {
    const users = (Array.isArray(history) ? history : [])
      .filter(function (turn) {
        return turn && turn.role === 'user' && typeof turn.content === 'string' && turn.content.trim();
      });
    if (!users.length) return 'Hi! ' + help;
    const message = users[users.length - 1].content.trim();
    const question = message.toLowerCase().replace(/[‘’]/g, "'").replace(/\s+/g, ' ');
    if (/\b(?:what(?:'s| is) my name|do you (?:know|remember) my name|who am i|tell me my name)\b/.test(question)) {
      for (let i = users.length - 1; i >= users.length - 1; i--) {
        const name = declaredName(users[i].content);
        if (name) return 'Your name is ' + name + '.';
      }
      return 'I don’t know your name yet. Try “My name is Alex.”';
    }
    const name = declaredName(message);
    if (name) return 'Nice to meet you, ' + name + '! Ask me “What’s my name?”';
    if (/\b(?:offline|simulate|simulated|how (?:does (?:this|it)|do you) work|local)\b/.test(question)) {
      return 'I scan the user messages in this tab for the latest name you shared. The same history gives the same answer: no model runs and no API call is made.';
    }
    if (/\b(?:help|example|examples|try|what can you do)\b/.test(question)) return help;
    if (/^(?:hi|hello|hey|good morning|good evening)\b/.test(question)) return 'Hi there! ' + help;
    if (/^(?:thanks|thank you)\b/.test(question)) return 'You’re welcome!';
    return 'This local demo only has a few rules, so I can’t answer that one. ' + help;
  }

  function make(tag, className, value) {
    const item = document.createElement(tag);
    if (className) item.className = className;
    if (value !== undefined) item.textContent = value;
    return item;
  }

  function messageNode(turn) {
    const user = turn.role === 'user';
    const item = make('li', 'chat-turn ' + (user ? 'chat-user' : 'chat-assistant'));
    item.append(make('span', 'chat-speaker', user ? 'You' : 'Simulator'),
      make('p', 'chat-message', turn.content));
    return item;
  }

  function mount(root) {
    const view = make('section', 'chat');
    view.setAttribute('aria-label', 'Chat lab');
    const header = make('header', 'chat-intro');
    header.append(make('p', 'chat-eyebrow', 'Experiment 01 / Conversation'),
      make('h2', 'chat-title', 'Chat lab'),
      make('p', 'chat-subtitle', 'Teach the simulator your name, then ask it what it remembers.'));

    const panel = make('div', 'chat-panel');
    const bar = make('div', 'chat-bar');
    const engine = make('span', 'chat-engine', 'Local simulation');
    const count = make('span', 'chat-count');
    function showCount() {
      count.textContent = turns.length + (turns.length === 1 ? ' message' : ' messages');
    }
    showCount();
    bar.append(engine, count);

    const transcript = make('div', 'chat-transcript');
    transcript.tabIndex = 0;
    transcript.setAttribute('role', 'log');
    transcript.setAttribute('aria-label', 'Conversation history');
    transcript.setAttribute('aria-live', 'polite');
    transcript.setAttribute('aria-relevant', 'additions');
    const list = make('ol', 'chat-list');
    const empty = make('div', 'chat-empty');
    empty.append(make('strong', '', 'No conversation yet.'),
      make('p', '', 'Send the first quick prompt below, or introduce yourself in your own words.'));
    if (!turns.length) transcript.append(empty);
    transcript.append(list);
    for (const turn of turns) list.append(messageNode(turn));

    const form = make('form', 'chat-form');
    const label = make('label', 'chat-label');
    const input = make('textarea', 'chat-input');
    input.rows = 2;
    input.maxLength = 2000;
    input.placeholder = 'Type a message…';
    input.value = draft;
    label.append(make('span', '', 'Your message'), input);
    const actions = make('div', 'chat-actions');
    const send = make('button', 'chat-send', 'Send message');
    send.type = 'submit';
    send.disabled = !draft.trim();
    actions.append(make('span', 'chat-hint', 'Enter to send · Shift + Enter for a new line'), send);
    input.addEventListener('input', function () {
      draft = input.value;
      send.disabled = !draft.trim();
    });
    input.addEventListener('keydown', function (event) {
      if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        if (!send.disabled && !event.repeat) form.requestSubmit();
      }
    });
    function post(value) {
      const content = value.trim();
      if (!content) return;
      const user = {role: 'user', content: content};
      turns.push(user);
      const bot = {role: 'assistant', content: reply(turns)};
      turns.push(bot);
      empty.remove();
      list.append(messageNode(user), messageNode(bot));
      showCount();
      transcript.scrollTop = transcript.scrollHeight;
    }
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      if (!input.value.trim()) return;
      post(input.value);
      input.value = '';
      draft = '';
      send.disabled = true;
      input.focus();
    });
    form.append(label, actions);

    const quick = make('div', 'chat-quick');
    const choices = make('div', 'chat-choices');
    for (const prompt of prompts) {
      const button = make('button', 'chat-prompt', prompt);
      button.type = 'button';
      button.addEventListener('click', function () { post(prompt); });
      choices.append(button);
    }
    quick.append(make('span', 'chat-label-text', 'Quick prompts'), choices);
    panel.append(bar, transcript, quick, form);
    view.append(header, panel);
    root.replaceChildren(view);
    transcript.scrollTop = transcript.scrollHeight;
  }

  function reset() {
    turns = [];
    draft = '';
  }

  window.PlayChat = {mount: mount, reset: reset, reply: reply};
}());
