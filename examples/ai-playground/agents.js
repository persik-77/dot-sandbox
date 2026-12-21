(function () {
  'use strict';

  function active(tasks) {
    return tasks.reduce(function (n, task) {
      return n + (task.status === 'running' ? 1 : 0);
    }, 0);
  }

  function enqueue(tasks, task) {
    var seen = new Set();
    return tasks.concat([task]).filter(function (entry) {
      if (seen.has(entry.id)) return false;
      seen.add(entry.id);
      return true;
    });
  }

  var crew = [
    { name: 'Scout', specialty: 'Research', sample: 'Map a research question', steps: ['List questions', 'Compare clues', 'Summarize findings'] },
    { name: 'Scribe', specialty: 'Writing', sample: 'Draft a release note', steps: ['Outline the note', 'Write a draft', 'Tighten the copy'] },
    { name: 'Prism', specialty: 'Analysis', sample: 'Compare two sample datasets', steps: ['Inspect columns', 'Compare groups', 'Describe differences'] },
    { name: 'Mason', specialty: 'Planning', sample: 'Plan a small feature', steps: ['Define scope', 'Split milestones', 'Order the work'] },
    { name: 'Gauge', specialty: 'Review', sample: 'Review a sample checklist', steps: ['Read criteria', 'Check each item', 'Summarize gaps'] },
    { name: 'Atlas', specialty: 'Organization', sample: 'Organize a project index', steps: ['Sort topics', 'Group entries', 'Label sections'] }
  ];
  var states = ['queued', 'running', 'done', 'failed'];

  function empty() {
    return { tasks: [], progress: new Map(), events: [], next: 1, pick: 0, draft: '', filter: 'all' };
  }

  var state = empty();

  function el(tag, cls, value) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (value !== undefined) node.textContent = value;
    return node;
  }

  function record(task, message) {
    state.events.push({ task: task.id, title: task.title, agent: task.agent, status: task.status, message: message });
  }

  function mount(root) {
    var wrap = el('div', 'agents');
    var board = el('div', 'ag-board');
    var announce = el('div', 'ag-sr');
    announce.setAttribute('role', 'status');
    wrap.append(board, announce);
    root.replaceChildren(wrap);

    function button(label, fn, cls) {
      var b = el('button', cls || 'ag-button', label);
      b.type = 'button';
      b.addEventListener('click', fn);
      return b;
    }

    function redraw(message, key) {
      draw();
      if (key) {
        var next = Array.from(board.querySelectorAll('[data-ag-key]')).find(function (node) {
          return node.dataset.agKey === key;
        });
        if (next) next.focus();
      }
      announce.textContent = message;
    }

    function dispatch() {
      var agent = crew[state.pick];
      var title = state.draft.trim() || agent.sample;
      var task = { id: 'T' + String(state.next++).padStart(3, '0'), agent: agent.name, title: title, status: 'queued' };
      state.tasks = enqueue(state.tasks, task);
      state.progress.set(task.id, 0);
      record(task, 'Added to queue');
      state.draft = '';
      redraw(task.id + ' queued for ' + agent.name + '.', 'dispatch');
    }

    function busy(name) {
      return state.tasks.some(function (t) { return t.agent === name && t.status === 'running'; });
    }

    function action(task, agent, verb) {
      var live = state.tasks.find(function (item) { return item.id === task.id; });
      if (!live || live !== task) return;
      var step = state.progress.get(task.id);
      var status = task.status;
      var message;
      if (verb === 'Start' && status === 'queued' && !busy(task.agent)) {
        status = 'running'; step = 0; message = 'Started: ' + agent.steps[step];
      } else if (verb === 'Advance' && status === 'running' && step < agent.steps.length - 1) {
        step += 1; message = 'Advanced: ' + agent.steps[step];
      } else if (verb === 'Finish' && status === 'running' && step === agent.steps.length - 1) {
        status = 'done'; message = 'Finished all steps';
      } else if (verb === 'Fail' && status === 'running') {
        status = 'failed'; message = 'Failure simulated at step ' + (step + 1);
      } else if (verb === 'Retry' && status === 'failed') {
        status = 'queued'; step = 0; message = 'Queued for retry';
      } else {
        return;
      }
      var changed = Object.assign({}, task, { status: status });
      state.tasks = state.tasks.map(function (item) { return item.id === task.id ? changed : item; });
      state.progress.set(task.id, step);
      record(changed, message);
      redraw(task.id + ': ' + message + '.', 'row-' + task.id);
    }

    function statusTag(value) {
      return el('span', 'ag-tag ag-' + value, value);
    }

    function roster() {
      var panel = el('section', 'ag-panel');
      panel.append(el('div', 'ag-eyebrow', '01 / Dispatch'), el('h3', '', 'Choose an agent'));
      var form = el('form');
      var choices = el('fieldset', 'ag-choices');
      choices.append(el('legend', 'ag-sr', 'Agent roster'));
      var title = el('input', 'ag-input');
      title.type = 'text';
      title.maxLength = 180;
      title.value = state.draft;
      title.placeholder = crew[state.pick].sample;
      title.addEventListener('input', function () { state.draft = title.value; });
      var field = el('label', 'ag-title-field');
      field.append(el('span', '', 'Task title (optional)'), title);
      crew.forEach(function (agent, idx) {
        var label = el('label', 'ag-choice');
        var radio = el('input', 'ag-sr');
        radio.type = 'radio';
        radio.name = 'play-agents-roster';
        radio.value = agent.name;
        radio.checked = idx === state.pick;
        var card = el('span', 'ag-card');
        card.append(el('span', 'ag-code', String(idx + 1).padStart(2, '0')), el('strong', '', agent.name), el('small', '', agent.specialty));
        radio.addEventListener('change', function () {
          if (radio.checked) { state.pick = idx; title.placeholder = agent.sample; }
        });
        label.append(radio, card);
        choices.append(label);
      });
      var inputs = el('div', 'ag-formline');
      var add = el('button', 'ag-button ag-primary', 'Queue task');
      add.type = 'submit';
      add.dataset.agKey = 'dispatch';
      inputs.append(field, add);
      form.append(choices, inputs, el('p', 'ag-hint', 'Leave the title blank to use the selected agent’s sample task.'));
      form.addEventListener('submit', function (event) { event.preventDefault(); dispatch(); });
      panel.append(form);
      return panel;
    }

    function queue() {
      var panel = el('section', 'ag-panel');
      panel.append(el('div', 'ag-eyebrow', '02 / Workbench'), el('h3', '', 'Task queue'),
        el('p', 'ag-hint', 'Start a task, advance through its three steps, then finish it. Each agent runs one task at a time.'));
      if (!state.tasks.length) {
        panel.append(el('p', 'ag-empty', 'No tasks yet. Pick an agent above and queue your first task.'));
        return panel;
      }
      var list = el('ol', 'ag-list');
      state.tasks.forEach(function (task) {
        var agent = crew.find(function (a) { return a.name === task.agent; });
        var item = el('li', 'ag-item');
        item.tabIndex = -1;
        item.dataset.agKey = 'row-' + task.id;
        var meta = el('div', 'ag-entry-head');
        meta.append(el('span', 'ag-id', task.id + ' / ' + task.agent), statusTag(task.status));
        item.append(meta, el('strong', 'ag-item-title', task.title));
        var controls = el('div', 'ag-actions');
        function add(caption, verb) {
          var b = button(caption, function () { action(task, agent, verb); });
          b.setAttribute('aria-label', caption + ': ' + task.id);
          controls.append(b);
          return b;
        }
        if (task.status === 'queued') {
          if (busy(task.agent)) item.append(el('p', 'ag-hint', 'Waiting for ' + task.agent + ' to finish its running task.'));
          var start = add('Start', 'Start');
          start.disabled = busy(task.agent);
        } else if (task.status === 'running') {
          var step = state.progress.get(task.id);
          item.append(el('p', 'ag-step', 'Step ' + (step + 1) + '/3 · ' + agent.steps[step]));
          if (step < agent.steps.length - 1) add('Advance', 'Advance');
          else add('Finish', 'Finish');
          add('Simulate failure', 'Fail');
        } else if (task.status === 'failed') {
          add('Retry', 'Retry');
        }
        if (controls.childElementCount) item.append(controls);
        list.append(item);
      });
      panel.append(list);
      return panel;
    }

    function history() {
      var panel = el('section', 'ag-panel');
      panel.append(el('div', 'ag-eyebrow', '03 / Event log'), el('h3', '', 'Task history'));
      var field = el('label', 'ag-filter');
      field.append(el('span', '', 'Filter by status'));
      var select = el('select', 'ag-select');
      select.dataset.agKey = 'filter';
      ['all'].concat(states).forEach(function (value) {
        var option = el('option', '', value === 'all' ? 'All statuses' : value[0].toUpperCase() + value.slice(1));
        option.value = value;
        option.selected = value === state.filter;
        select.append(option);
      });
      select.addEventListener('change', function () {
        state.filter = select.value;
        redraw('Showing ' + select.selectedOptions[0].textContent + '.', 'filter');
      });
      field.append(select); panel.append(field);
      var list = el('ol', 'ag-list');
      for (var i = state.events.length - 1; i >= 0; i--) {
        var ev = state.events[i];
        if (state.filter !== 'all' && ev.status !== state.filter) continue;
        var item = el('li', 'ag-event');
        var meta = el('div', 'ag-entry-head');
        meta.append(el('span', 'ag-id', '#' + (i + 1) + ' · ' + ev.task + ' / ' + ev.agent), statusTag(ev.status));
        item.append(meta, el('strong', '', ev.message), el('span', 'ag-hint', ev.title));
        list.append(item);
      }
      panel.append(list.childElementCount ? list : el('p', 'ag-empty', state.events.length ? 'No events match this filter.' : 'Your local actions will appear here, newest first.'));
      return panel;
    }

    function draw() {
      var heading = el('header', 'ag-heading');
      heading.append(el('div', 'ag-eyebrow', 'Local simulation'), el('h2', '', 'Agent workbench'),
        el('p', 'ag-intro', 'You drive every step. These six simulated agents never call a model or run in the background.'));
      var counts = el('dl', 'ag-counts');
      states.forEach(function (s) {
        var pair = el('div');
        var n = s === 'running' ? active(state.tasks) : state.tasks.filter(function (t) { return t.status === s; }).length;
        pair.append(el('dt', '', s), el('dd', '', String(n)));
        counts.append(pair);
      });
      var split = el('div', 'ag-split');
      split.append(queue(), history());
      board.replaceChildren(heading, counts, roster(), split);
    }
    draw();
  }

  function reset() {
    state = empty();
  }

  window.PlayAgents = { mount: mount, reset: reset, active: active, enqueue: enqueue };
}());
