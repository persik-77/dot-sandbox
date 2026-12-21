(function () {
  'use strict';

  const HEADER = 'id,model,tokens,cents';
  const SAMPLE = "id,model,tokens,cents\nrun-101,Atlas Small,840,3\nrun-102,Atlas Pro,1600,12\nrun-103,Ember Local,480,0\nrun-104,Atlas Small,1160,5\nrun-102,Atlas Pro,1600,12\nrun-105,Atlas Pro,920,7\nrun-106,Ember Local,600,0\n";
  const LIMIT = 512 * 1024;
  const count = new Intl.NumberFormat('en-US');
  let ledger = null;
  let draft = '';
  let note = '';
  let isError = false;
  let generation = 0;
  let exportURL = null;

  function parse(csv) {
    if (typeof csv !== 'string') throw new TypeError('Expected CSV text.');
    const lines = csv.replace(/^\uFEFF/, '').replace(/\r\n/g, '\n').split('\n');
    if (lines[lines.length - 1] === '') lines.pop();
    if (lines.shift() !== HEADER) throw new Error('Line 1: expected header ' + HEADER + '.');
    return lines.map(function (line, i) {
      const prefix = 'Line ' + (i + 2) + ': ';
      if (/["\u0000-\u001f\u007f]/u.test(line)) {
        throw new Error(prefix + 'use plain unquoted fields without control characters.');
      }
      const fields = line.split(',').map(function (value) { return value.trim(); });
      if (fields.length !== 4) throw new Error(prefix + 'expected four comma-separated fields.');
      const [id, model, tokenText, centText] = fields;
      if (!id || !model) throw new Error(prefix + 'id and model must not be blank.');
      if (/^[=+@-]/.test(id) || /^[=+@-]/.test(model)) {
        throw new Error(prefix + 'id and model cannot start with a spreadsheet formula sign (=, +, -, @).');
      }
      return {id: id, model: model, tokens: readInteger(tokenText, prefix + 'tokens'), cents: readInteger(centText, prefix + 'cents')};
    });
  }

  function readInteger(text, label) {
    const n = Number(text);
    if (!/^[0-9]+$/.test(text) || !Number.isSafeInteger(n)) {
      throw new Error(label + ' must be a nonnegative safe whole number.');
    }
    return n;
  }

  function totals(rows) {
    if (!Array.isArray(rows)) throw new TypeError('Expected a list of rows.');
    const seen = new Set();
    let tokens = 0;
    let cents = 0;
    for (const row of rows) {
      if (!row || typeof row.id !== 'string' || row.id.trim() === '' ||
          !Number.isSafeInteger(row.tokens) || row.tokens < 0 ||
          !Number.isSafeInteger(row.cents) || row.cents < 0) {
        throw new Error('Each row needs an id and nonnegative safe whole numbers.');
      }
      if (seen.has(row.id)) continue;
      seen.add(row.id);
      tokens += row.tokens;
      cents += row.cents;
      if (!Number.isSafeInteger(tokens) || !Number.isSafeInteger(cents)) {
        throw new Error('The combined usage exceeds the safe integer range.');
      }
    }
    return {tokens: tokens, cents: cents};
  }

  function breakdown(rows) {
    const seen = new Set();
    const groups = new Map();
    for (const row of rows) {
      if (seen.has(row.id)) continue;
      seen.add(row.id);
      const group = groups.get(row.model) || {name: row.model, requests: 0, tokens: 0, cents: 0};
      group.requests += 1;
      group.tokens += row.tokens;
      group.cents += row.cents;
      groups.set(row.model, group);
    }
    return {
      unique: seen.size,
      groups: Array.from(groups.values()).sort(function (a, b) {
        return b.tokens - a.tokens || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
      })
    };
  }

  function serialize(rows) {
    const lines = [HEADER];
    rows.forEach(function (r) { lines.push([r.id, r.model, r.tokens, r.cents].join(',')); });
    return lines.join('\n') + '\n';
  }

  function money(cents) {
    const digits = String(cents).padStart(3, '0');
    return '$' + count.format(Number(digits.slice(0, -2))) + '.' + digits.slice(-2);
  }

  function node(tag, className, value) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (value !== undefined) el.textContent = value;
    return el;
  }

  function button(label, className) {
    const b = node('button', className, label);
    b.type = 'button';
    return b;
  }

  function revokeExport() {
    if (exportURL !== null) {
      URL.revokeObjectURL(exportURL);
      exportURL = null;
    }
  }

  function reset() {
    generation += 1;
    revokeExport();
    ledger = null;
    draft = '';
    note = '';
    isError = false;
  }

  function mount(root) {
    generation += 1;
    revokeExport();
    if (ledger === null) ledger = parse(SAMPLE);
    const wrap = node('section', 'usage');
    wrap.setAttribute('aria-label', 'Simulated usage');
    const heading = node('header', 'usage-head');
    heading.append(node('p', 'usage-kicker', 'LOCAL SIMULATION'), node('h2', '', 'Usage ledger'),
      node('p', 'usage-sub', 'Explore tokens and costs from a simulated run. No account data or API calls.'));
    const summary = node('div', 'usage-stats');
    const analytics = node('div', 'usage-analytics');
    const studio = node('section', 'usage-card usage-studio');
    studio.append(node('p', 'usage-kicker', 'DATA WORKBENCH'), node('h3', '', 'Import and export CSV'),
      node('p', 'usage-sub', 'Paste CSV or open a local file, then apply it to replace the ledger. Use whole tokens and integer cents. Limit: 512 KiB per file or 524,288 pasted characters.'));
    const csvLabel = node('label', 'usage-field', 'CSV text');
    const area = node('textarea', 'usage-input');
    area.rows = 5;
    area.spellcheck = false;
    area.placeholder = HEADER + '\nrun-001,Atlas Small,840,3';
    area.value = draft;
    csvLabel.append(area);
    const pickerLabel = node('label', 'usage-field', 'Open local CSV into editor');
    const picker = node('input', 'usage-picker');
    picker.type = 'file';
    picker.accept = '.csv,text/csv';
    pickerLabel.append(picker);
    const actions = node('div', 'usage-actions');
    const apply = button('Apply CSV', 'usage-action usage-primary');
    const example = button('Load sample', 'usage-action');
    const download = node('a', 'usage-action', 'Export ledger');
    download.download = 'playground-usage.csv';
    const feedback = node('p', 'usage-note');
    feedback.setAttribute('role', 'status');
    feedback.setAttribute('aria-live', 'polite');
    actions.append(apply, example, download);
    studio.append(csvLabel, pickerLabel, actions, feedback);
    wrap.append(heading, summary, analytics, studio);
    root.replaceChildren(wrap);

    function announce(message, bad) {
      note = message;
      isError = Boolean(bad);
      feedback.classList.toggle('usage-error', isError);
      feedback.textContent = note;
      area.setAttribute('aria-invalid', String(isError));
    }

    function repaint() {
      const sum = totals(ledger);
      const stats = breakdown(ledger);
      const duplicateCount = ledger.length - stats.unique;
      summary.replaceChildren();
      [[count.format(sum.tokens), 'Total tokens'], [money(sum.cents), 'Simulated cost'],
       [count.format(stats.unique), 'Unique requests']].forEach(function (metric) {
        const card = node('div', 'usage-stat');
        card.append(node('span', 'usage-label', metric[1]), node('strong', '', metric[0]));
        summary.append(card);
      });
      const chart = node('section', 'usage-card');
      chart.append(node('p', 'usage-kicker', 'TOKEN MIX'), node('h3', '', 'Tokens by model'),
        node('p', 'usage-sub', 'Share of all deduplicated tokens. Models are sorted from most tokens to least.'));
      const list = node('ul', 'usage-bars');
      const visible = stats.groups.slice(0, 12);
      visible.forEach(function (g) {
        const item = node('li');
        const line = node('div', 'usage-bar-label');
        const ratio = sum.tokens ? 100 * (g.tokens / sum.tokens) : 0;
        const percent = ratio > 0 && ratio < 0.1 ? '<0.1%' : ratio.toLocaleString('en-US', {maximumFractionDigits: 1}) + '%';
        line.append(node('span', '', g.name), node('strong', '', percent));
        const bar = node('progress', 'usage-bar');
        bar.max = sum.tokens || 1;
        bar.value = g.tokens;
        bar.setAttribute('aria-label', g.name + ': ' + count.format(g.tokens) + ' tokens, ' + percent);
        item.append(line, bar);
        list.append(item);
      });
      if (visible.length) chart.append(list);
      else chart.append(node('p', 'usage-empty', 'No requests yet. Apply a CSV or load the sample below.'));
      if (stats.groups.length > visible.length) {
        chart.append(node('p', 'usage-sub', 'Chart shows the top 12 models. Export includes all rows.'));
      }
      const detail = node('section', 'usage-card');
      detail.append(node('p', 'usage-kicker', 'REQUEST ACCOUNTING'), node('h3', '', 'Model breakdown'));
      const explanation = count.format(ledger.length) + ' CSV rows · ' + count.format(duplicateCount) +
        ' duplicate ' + (duplicateCount === 1 ? 'ID' : 'IDs') + ' skipped. The first row for each ID counts.';
      detail.append(node('p', 'usage-sub', explanation));
      const breakdownModels = stats.groups.slice(0, 100);
      if (breakdownModels.length) {
        const table = node('table', 'usage-table');
        table.setAttribute('aria-label', 'Request, token and cost totals by model');
        const head = table.createTHead().insertRow();
        ['Model', 'Requests', 'Tokens', 'USD'].forEach(function (label) {
          const cell = node('th', '', label);
          cell.scope = 'col';
          head.append(cell);
        });
        const body = table.createTBody();
        breakdownModels.forEach(function (g) {
          const row = body.insertRow();
          const name = node('th', '', g.name);
          name.scope = 'row';
          row.append(name, node('td', '', count.format(g.requests)), node('td', '', count.format(g.tokens)), node('td', '', money(g.cents)));
        });
        const scroller = node('div', 'usage-scroll');
        scroller.tabIndex = 0;
        scroller.setAttribute('role', 'region');
        scroller.setAttribute('aria-label', 'Model totals, scroll horizontally if needed');
        scroller.append(table);
        detail.append(scroller);
        if (stats.groups.length > breakdownModels.length) detail.append(node('p', 'usage-sub', 'Showing the first 100 models. Totals and export include every model.'));
      } else {
        detail.append(node('p', 'usage-empty', 'No model totals to display.'));
      }
      analytics.replaceChildren(chart, detail);
      revokeExport();
      exportURL = URL.createObjectURL(new Blob([serialize(ledger)], {type: 'text/csv;charset=utf-8'}));
      download.href = exportURL;
    }

    area.addEventListener('input', function () {
      generation += 1;
      draft = area.value;
      announce('', false);
    });
    picker.addEventListener('change', async function () {
      const file = picker.files && picker.files[0];
      if (!file) return;
      picker.value = '';
      const ticket = ++generation;
      if (file.size > LIMIT) { announce('File exceeds 512 KiB. Ledger unchanged.', true); return; }
      try {
        const value = await file.text();
        if (ticket !== generation || !root.contains(wrap) || !wrap.isConnected) return;
        draft = value;
        area.value = value;
        announce('File opened in the editor. Choose Apply CSV to use it.', false);
      } catch (error) {
        if (ticket === generation && root.contains(wrap) && wrap.isConnected) announce('Could not read the file. Ledger unchanged.', true);
      }
    });
    apply.addEventListener('click', function () {
      generation += 1;
      draft = area.value;
      let next;
      try {
        if (draft.length > LIMIT) throw new Error('Pasted text exceeds 524,288 characters.');
        next = parse(draft);
        totals(next);
      } catch (error) {
        announce(error.message + ' Ledger unchanged.', true);
        return;
      }
      ledger = next;
      repaint();
      announce('Imported ' + count.format(ledger.length) + ' CSV rows. Export includes duplicate rows; totals do not.', false);
    });
    example.addEventListener('click', function () {
      generation += 1;
      draft = SAMPLE;
      area.value = draft;
      announce('Sample loaded in the editor. Choose Apply CSV to replace the ledger.', false);
    });
    repaint();
    announce(note, isError);
  }

  window.PlayUsage = {mount: mount, reset: reset, parse: parse, totals: totals};
}());
