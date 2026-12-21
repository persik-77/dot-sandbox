(function () {
  'use strict';

  const ids = ['chat', 'agents', 'usage'];
  const names = {chat: 'Chat', agents: 'Agents', usage: 'Usage'};
  const modules = {chat: window.PlayChat, agents: window.PlayAgents, usage: window.PlayUsage};
  const get = id => document.getElementById(id);
  const tab = id => get('tab-' + id);
  const panel = id => get('panel-' + id);
  const root = id => get('root-' + id);
  const reset = get('reset');
  const box = get('reset-box');
  const notice = get('notice');
  let selected = null;

  function route() {
    const id = window.location.hash.slice(1);
    return ids.includes(id) ? id : 'chat';
  }

  function closeReset(restoreFocus) {
    box.hidden = true;
    reset.setAttribute('aria-expanded', 'false');
    if (restoreFocus) reset.focus();
  }

  function mount(id) {
    const container = root(id);
    container.replaceChildren();
    try {
      if (!modules[id] || typeof modules[id].mount !== 'function') {
        container.textContent = names[id] + ' is unavailable. Check that its script is beside index.html.';
        return false;
      }
      modules[id].mount(container);
      return true;
    } catch {
      container.textContent = names[id] + ' could not open. Try resetting the demo.';
      return false;
    }
  }

  function show(id) {
    if (selected === id) return;
    const wasInPanel = selected !== null && panel(selected).contains(document.activeElement);
    const wasOnTab = ids.some(key => tab(key) === document.activeElement);
    const wasInBox = box.contains(document.activeElement);
    closeReset(false);
    notice.textContent = '';
    for (const key of ids) {
      const current = key === id;
      tab(key).setAttribute('aria-selected', String(current));
      tab(key).tabIndex = current ? 0 : -1;
      panel(key).hidden = !current;
    }
    selected = id;
    document.title = names[id] + ' · AI Playground';
    mount(id);
    if (wasInPanel || wasOnTab || wasInBox) tab(id).focus();
  }

  function select(id) {
    if (window.location.hash !== '#' + id) window.location.hash = id;
    show(id);
  }

  ids.forEach((id, i) => {
    const button = tab(id);
    button.addEventListener('click', () => select(id));
    button.addEventListener('keydown', event => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      let next;
      switch (event.key) {
        case 'ArrowLeft': next = (i + ids.length - 1) % ids.length; break;
        case 'ArrowRight': next = (i + 1) % ids.length; break;
        case 'Home': next = 0; break;
        case 'End': next = ids.length - 1; break;
        default: return;
      }
      event.preventDefault();
      select(ids[next]);
      tab(ids[next]).focus();
    });
  });
  document.querySelector('.skip').addEventListener('click', event => {
    event.preventDefault();
    panel(selected).focus();
  });
  reset.addEventListener('click', () => {
    if (!box.hidden) {
      closeReset(true);
      return;
    }
    notice.textContent = '';
    box.hidden = false;
    reset.setAttribute('aria-expanded', 'true');
    get('keep').focus();
  });
  get('keep').addEventListener('click', () => closeReset(true));
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !box.hidden) {
      event.preventDefault();
      closeReset(true);
    }
  });
  get('confirm-reset').addEventListener('click', () => {
    const incomplete = [];
    for (const id of ids) {
      try {
        modules[id].reset();
        root(id).replaceChildren();
      } catch {
        incomplete.push(names[id]);
      }
    }
    closeReset(true);
    const ready = mount(selected);
    if (incomplete.length) {
      notice.textContent = 'Could not reset: ' + incomplete.join(', ') + '.';
    } else {
      notice.textContent = ready ? 'All three tools have been reset.' : 'Demo reset, but this tool could not open.';
    }
  });
  window.addEventListener('hashchange', () => show(route()));
  show(route());
}());
