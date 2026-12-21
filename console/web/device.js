// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
'use strict';

// The demo fan's phone, beside the map. Three faces: a lock screen where a push drops in, a mail
// view for the email a campaign would send, and a profile card for the Fan 360. Everything shown
// comes from a result the console already has; the phone only paces how it appears.
const Device = (() => {
  function node(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === 'class') el.className = v; else el.setAttribute(k, v === true ? '' : String(v));
    }
    for (const c of children.flat()) if (c !== undefined && c !== null && c !== false) el.append(c instanceof Node ? c : document.createTextNode(String(c)));
    return el;
  }
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const now = () => new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
  const today = () => new Date().toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' });

  class Phone {
    constructor(mount) {
      this.screen = node('div', { class: 'dev-screen lock' });
      this.clockEl = node('div', { class: 'dev-clock' }, now());
      this.status = node('div', { class: 'dev-status' }, 'The demo fan\u2019s phone');
      mount.classList.add('device-wrap');
      mount.replaceChildren(
        node('div', { class: 'device', 'aria-label': 'The demo fan\u2019s phone' },
          node('div', { class: 'dev-notch', 'aria-hidden': 'true' }),
          node('div', { class: 'dev-top' }, this.clockEl, node('div', { class: 'dev-date' }, today())),
          this.screen),
        this.status);
      this.seq = 0;
      this.lock('Run a scene to see what the demo fan would receive.');
    }

    caption(text) { this.status.textContent = text; }

    lock(hint = '') {
      this.seq += 1;
      this.clockEl.textContent = now();
      this.screen.className = 'dev-screen lock';
      this.screen.replaceChildren(node('div', { class: 'dev-hint' }, hint));
    }

    /** A push notification drops onto the lock screen. */
    async notify({ app, title, body, meta }) {
      const seq = ++this.seq;
      this.screen.className = 'dev-screen lock';
      this.screen.replaceChildren();
      await wait(350);
      if (seq !== this.seq) return;
      this.screen.append(node('div', { class: 'dev-note drop' },
        node('div', { class: 'dev-note-head' }, node('span', { class: 'dev-app' }, app.slice(0, 1)), node('span', { class: 'dev-app-name' }, app.toUpperCase()), node('span', { class: 'dev-when' }, 'now')),
        node('div', { class: 'dev-note-title' }, title),
        node('div', { class: 'dev-note-body' }, body),
        meta ? node('div', { class: 'dev-note-meta' }, meta) : null));
      this.caption('Decided and recorded. Not sent: the lane runs dry.');
    }

    /** The email the campaign would send, opened in the mail app. */
    mail({ from, to, subject, body, notice, competition, eyebrow, headline, details = [], cta }) {
      this.seq += 1;
      this.screen.className = 'dev-screen mail';
      this.screen.replaceChildren(
        node('div', { class: 'dev-mail-bar' }, 'Inbox'),
        node('div', { class: 'dev-mail drop' },
          node('div', { class: 'dev-mail-from' }, from.split('@')[0], node('span', {}, `@${from.split('@')[1]}`)),
          node('div', { class: 'dev-mail-to' }, `To: ${to}`),
          headline !== subject ? node('div', { class: 'dev-mail-subject' }, subject) : null,
          competition ? node('div', { class: 'dev-mail-head' }, competition) : null,
          eyebrow ? node('div', { class: 'dev-mail-eyebrow' }, eyebrow) : null,
          headline ? node('div', { class: 'dev-mail-headline' }, headline) : null,
          ...body.split('\n\n').map((p) => node('p', { class: 'dev-mail-body' }, p)),
          details.length ? node('dl', { class: 'dev-mail-details' }, details.flatMap(([k, v]) => [node('dt', {}, k), node('dd', {}, v)])) : null,
          cta ? node('div', { class: 'dev-mail-cta' }, cta) : null,
          node('div', { class: 'dev-mail-fine' }, notice)));
      this.screen.scrollTop = 0;
      this.caption('What the one demo fan would receive. Scroll the phone to read it all. Nothing was sent.');
    }

    /** The Fan 360 as the club's app would show it. */
    profile({ name, club, scenario, sources, prefs }) {
      this.seq += 1;
      this.screen.className = 'dev-screen card';
      this.screen.replaceChildren(
        node('div', { class: 'dev-card drop' },
          node('div', { class: 'dev-card-label' }, 'Fan 360'),
          node('div', { class: 'dev-card-name' }, name),
          club ? node('div', { class: 'dev-card-club' }, club) : null,
          node('div', { class: 'dev-card-scenario' }, scenario),
          node('div', { class: 'dev-card-label' }, 'Known from'),
          node('ul', { class: 'dev-card-sources' }, sources.map((s) => node('li', {}, s))),
          node('div', { class: 'dev-card-label' }, 'Says yes to'),
          node('div', { class: 'dev-card-prefs' }, prefs.length ? prefs.join(' \u00b7 ') : 'nothing yet')));
      this.caption('One fan ID, one profile, the latest preferences.');
    }

    /** The guardrails scene: the phone shows a locked screen and says why. */
    sealed(ready) {
      this.seq += 1;
      this.screen.className = 'dev-screen lock';
      this.screen.replaceChildren(node('div', { class: 'dev-empty' },
        node('div', { class: 'dev-empty-big' }, ready ? 'Nothing arrives' : 'Not ready'),
        ready ? 'Every campaign is dormant and push runs dry. A real fan\u2019s phone stays like this.' : 'A guardrail check failed. See the steps.'));
      this.caption(ready ? 'READY: the demo can run.' : 'Fix the failed check before the demo.');
    }
  }

  return { Phone };
})();
