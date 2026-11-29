(function () {
    'use strict';

    const {onSwap, onSwapSuccess} = bsnCommon;

    // Artist image modal
    onSwap('artistImageModalBody', () => Alpine.store('modal').show('artistImageModal'));
    onSwapSuccess('artistImageList', () => {
        const store = Alpine.store('modal');
        if (store.current !== 'artistImageModal') return;
        store.hide('artistImageModal');
        document.getElementById('artistImageModalBody').innerHTML = '';     // no stale preview next time
    });

    // Alpine components (tabs, notification cards, beets import, checkbox-group toggles)
    // (registered on 'alpine:init' so they exist before CSP build parses x-data)
    document.addEventListener('alpine:init', () => {
        Alpine.data('tabs', () => ({
            active: 'users',
            validTabs: [],
            menuOpen: false,

            init() {
                this.validTabs = Array.from(this.$el.querySelectorAll('.tab[data-tab]')).map(t => t.dataset.tab);
                this.syncFromHash();
                window.addEventListener('hashchange', () => this.syncFromHash());
                this.initIndicator();
                this.initKeyboard();
            },

            // Arrow key navigation for tab list and small-screen section menu
            initKeyboard() {
                const nav = this.$el.querySelector('.tabs');
                if (nav) {
                    nav.addEventListener('keydown', event => {
                        const tabs = Array.from(nav.querySelectorAll('.tab'));
                        const i = tabs.indexOf(document.activeElement);
                        if (i < 0) return;
                        const last = tabs.length - 1;
                        const next = {
                            ArrowRight: i === last ? 0 : i + 1,
                            ArrowDown: i === last ? 0 : i + 1,
                            ArrowLeft: i === 0 ? last : i - 1,
                            ArrowUp: i === 0 ? last : i - 1,
                            Home: 0,
                            End: last
                        }[event.key];
                        if (next === undefined) return;
                        event.preventDefault();
                        this.set(tabs[next].dataset.tab);
                        tabs[next].focus();
                    });
                }

                const menu = this.$el.querySelector('.tab-menu');
                if (menu) {
                    menu.addEventListener('keydown', event => {
                        const items = Array.from(menu.querySelectorAll('.tab-menu-item'));
                        const i = items.indexOf(document.activeElement);
                        if (event.key === 'Escape' && this.menuOpen) {
                            this.closeMenu();
                            menu.querySelector('.tab-menu-toggle').focus();
                            return;
                        }
                        if (!this.menuOpen || !items.length) return;
                        let next;
                        if (event.key === 'ArrowDown') next = i < 0 || i === items.length - 1 ? 0 : i + 1;
                        else if (event.key === 'ArrowUp') next = i <= 0 ? items.length - 1 : i - 1;
                        else if (event.key === 'Home') next = 0;
                        else if (event.key === 'End') next = items.length - 1;
                        else return;
                        event.preventDefault();
                        items[next].focus();
                    });
                }
            },

            initIndicator() {
                const nav = this.$el.querySelector('.tabs');
                if (!nav) return;
                const ind = document.createElement('span');
                ind.className = 'tab-indicator';
                ind.setAttribute('aria-hidden', 'true');
                nav.prepend(ind);
                nav.classList.add('has-indicator', 'no-anim');

                const layout = () => {
                    const tabs = Array.from(nav.querySelectorAll('.tab'));
                    const cs = getComputedStyle(nav);
                    const inner = nav.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
                    if (!tabs.length || inner <= 0) return;
                    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
                    const gap = parseFloat(cs.columnGap) || 4;
                    const minW = 9 * rem;
                    const perRow = Math.max(1, Math.floor((inner + gap) / (minW + gap)));
                    const rows = Math.ceil(tabs.length / perRow);
                    const base = Math.floor(tabs.length / rows);
                    const bigRows = tabs.length % rows;           // rows have base + 1 tabs (placed last)
                    const sizes = [];
                    for (let r = 0; r < rows; r++) sizes.push(r >= rows - bigRows ? base + 1 : base);
                    const gcd = (a, b) => b ? gcd(b, a % b) : a;
                    const cols = sizes.reduce((acc, k) => acc * k / gcd(acc, k), 1);
                    nav.style.gridTemplateColumns = 'repeat(' + cols + ', minmax(0, 1fr))';
                    let i = 0;
                    sizes.forEach(k => {
                        for (let c = 0; c < k; c++) tabs[i++].style.gridColumn = 'span ' + (cols / k);
                    });
                };
                const place = () => {
                    const tab = nav.querySelector('.tab[data-tab="' + this.active + '"]');
                    if (!tab || !tab.offsetWidth) return;
                    ind.style.width = tab.offsetWidth + 'px';
                    ind.style.height = tab.offsetHeight + 'px';
                    ind.style.transform = 'translate(' + tab.offsetLeft + 'px,' + tab.offsetTop + 'px)';
                };
                this.$watch('active', place);
                if (window.ResizeObserver) {
                    new ResizeObserver(() => {
                        nav.classList.add('no-anim');
                        layout();
                        place();
                        requestAnimationFrame(() => requestAnimationFrame(() => nav.classList.remove('no-anim')));
                    }).observe(nav);
                }
                if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => {
                    nav.classList.add('no-anim');
                    layout();
                    place();
                    requestAnimationFrame(() => requestAnimationFrame(() => nav.classList.remove('no-anim')));
                });
                layout();
                place();
                requestAnimationFrame(() => requestAnimationFrame(() => nav.classList.remove('no-anim')));
            },

            syncFromHash() {
                const hash = (window.location.hash || '').slice(1);
                this.active = this.validTabs.includes(hash) ? hash : (this.validTabs[0] || 'users');
            },

            set(name) {
                this.active = name;
                history.replaceState(null, '', '#' + name);
            },

            pickTab(name) {
                this.set(name);
                this.menuOpen = false;
                this.$el.querySelector('.tab-menu-toggle')?.focus();
            },

            toggleMenu() {
                this.menuOpen = !this.menuOpen;
            },

            closeMenu() {
                this.menuOpen = false;
            },

            closeModal() {
                Alpine.store('modal').hide();
            }
        }));

        // Notification card

        Alpine.data('notificationCard', () => {
            const clearResult = card => card.querySelector('.notification-result')?.replaceChildren();
            let lastField = null;   // last title/body field user was in

            return {
                dirty: false,

                init() {
                    this.sync();
                    this.fillServices();
                },

                // Notification service picker
                fillServices() {
                    const select = this.$root.querySelector('.notification-service');
                    const services = JSON.parse(document.getElementById('notification-services')?.textContent || '[]');
                    select.append(...services.map((s, i) => new Option(s.name + ' (' + s.scheme + '://)', i)));
                    select._services = services;
                },

                pickService(event) {
                    const select = event.currentTarget;
                    const service = select._services[select.value];
                    select.value = '';
                    if (!service) return;

                    const card = this.$root;
                    const rows = card.querySelectorAll('.notification-url-row');
                    let input = [...rows].map(r => r.querySelector('input')).find(i => !i.value.trim());
                    if (!input) {
                        const row = rows[rows.length - 1].cloneNode(true);
                        rows[rows.length - 1].after(row);
                        input = row.querySelector('input');
                    }
                    input.value = service.template;
                    input.focus();
                    input.dispatchEvent(new Event('input', {bubbles: true}));

                    const hint = card.querySelector('.notification-service-hint');
                    hint.replaceChildren(service.name + ': ');
                    if (service.docs) {
                        const link = document.createElement('a');
                        link.href = service.docs;
                        link.target = '_blank';
                        link.rel = 'noopener';
                        link.textContent = 'setup instructions';
                        hint.append(link);
                    }
                    hint.hidden = false;
                },

                sync() {
                    this.dirty = this.$root.dataset.dirty === '1';   // e.g. card re-rendered after a type change
                    this.renderPreview();
                },

                renderPreview() {
                    const card = this.$root;
                    const samples = JSON.parse(card.dataset.samples);
                    if ('time' in samples) samples.time = new Date().toLocaleString('sv');
                    const unknown = new Set();

                    const fill = (el, text) => {
                        let pos = 0;
                        for (const m of text.matchAll(/\{(\w+)\}/g)) {
                            if (!(m[1] in samples)) {
                                unknown.add(m[1]);
                                continue;
                            }
                            el.append(text.slice(pos, m.index));
                            const mark = document.createElement('mark');
                            mark.className = 'variable-sample';
                            mark.textContent = samples[m[1]];
                            el.append(mark);
                            pos = m.index + m[0].length;
                        }
                        el.append(text.slice(pos));
                        return el;
                    };
                    const block = (cls, text) => {
                        const el = document.createElement('div');
                        el.className = cls;
                        return fill(el, text);
                    };

                    const title = card.querySelector('textarea[name="title"]').value.split(/\s+/).filter(Boolean).join(' ');
                    const body = card.querySelector('textarea[name="body"]').value.trim();
                    const box = document.createElement('div');
                    box.className = 'notification-preview-card';
                    box.append(block('notification-preview-title', title));
                    if (body) box.append(block('notification-preview-body', body));

                    const nodes = [box];
                    if (unknown.size) {
                        const warn = document.createElement('p');
                        warn.className = 'test-result test-result-fail';
                        warn.textContent = 'Unknown variable' + (unknown.size > 1 ? 's' : '') + ': '
                            + [...unknown].map(name => '{' + name + '}').join(', ') + ' (will be sent as written)';
                        nodes.push(warn);
                    }
                    card.querySelector('.notification-preview').replaceChildren(...nodes);
                },

                rememberField(event) {
                    if (event.target.matches('.notification-template')) lastField = event.target;
                },

                insertVariable(event) {
                    const card = event.currentTarget.closest('.notification-card');
                    const field = lastField?.isConnected ? lastField : card.querySelector('textarea[name="body"]');
                    field.focus();
                    field.setRangeText('{' + event.currentTarget.dataset.variable + '}', field.selectionStart, field.selectionEnd, 'end');
                    field.dispatchEvent(new Event('input', {bubbles: true}));   // dirty + refresh preview
                },

                markDirty(event) {
                    this.dirty = true;
                    clearResult(event.currentTarget);
                    this.renderPreview();
                },

                // Cancel on a never-saved notification -> delete
                discard(event) {
                    event.currentTarget.closest('.notification-row').remove();
                },

                // Keep one (empty) row so there is always somewhere to type
                removeUrl(event) {
                    const row = event.currentTarget.closest('.notification-url-row');
                    const card = row.closest('.notification-card');
                    if (row.parentElement.querySelectorAll('.notification-url-row').length > 1) row.remove();
                    else row.querySelector('input').value = '';
                    this.dirty = true;
                    clearResult(card);
                }
            };
        });

        // Beets import panel: status/log pushed over the admin SSE stream (with one initial poll on page load)
        Alpine.data('beetsImport', () => {
            const LABELS = {
                idle: 'Idle', running: 'Running…', needs_input: 'Waiting for input',
                completed: 'Completed', failed: 'Failed'
            };

            async function post(url, body) {
                const csrfInput = document.querySelector('input[name="csrf_token"]');
                const resp = await fetch(url, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: {
                        'Content-Type': 'application/x-www-form-urlencoded',
                        'X-CSRFToken': csrfInput ? csrfInput.value : ''
                    },
                    body: new URLSearchParams(body)
                });
                if (!resp.ok) throw new Error('HTTP ' + resp.status);
                return resp.json();
            }

            return {
                state: 'idle',
                statusPath: '',
                statusAction: 'Importing',
                starting: false,
                startMessage: '',
                startOk: true,
                inputMessage: '',
                inputOk: true,
                startUrl: '',       // inside a handler, $el is what fired the event
                inputUrl: '',
                stopUrl: '',
                statusUrl: '',
                logUrl: '',

                get live() {
                    return this.state === 'running' || this.state === 'needs_input';
                },
                get label() {
                    if (this.live && this.statusPath) {
                        return (this.state === 'running' ? this.statusAction + ' ' : 'Waiting for input on ') + this.statusPath;
                    }
                    return LABELS[this.state] || this.state;
                },
                get stdinPlaceholder() {
                    if (this.state === 'needs_input') return 'reply to beets…';
                    return this.live ? 'beets is working…' : 'beets is idle';
                },
                get startDisabled() {
                    return this.starting;
                },
                get inputResultClass() {
                    if (!this.inputMessage) return 'test-result';
                    return 'test-result ' + (this.inputOk ? 'test-result-ok' : 'test-result-fail');
                },
                get startResultClass() {
                    if (!this.startMessage) return 'test-result';
                    return 'test-result ' + (this.startOk ? 'test-result-ok' : 'test-result-fail');
                },

                init() {
                    const dash = document.getElementById('adminDashboard');
                    if (dash) dash.addEventListener('beets-import', event => this.onSse(event));

                    const d = this.$el.dataset;
                    this.startUrl = d.startUrl;
                    this.inputUrl = d.inputUrl;
                    this.stopUrl = d.stopUrl;
                    this.statusUrl = d.statusUrl;
                    this.logUrl = d.logUrl;
                    this.resync();

                    // Event stream pauses when tab is in the background, so catch up on every (re)connect
                    if (dash) dash.addEventListener('htmx:sse:after:connection', () => this.resync());
                },

                resync() {
                    if (this.statusUrl) {
                        fetch(this.statusUrl, {credentials: 'same-origin'})
                            .then(resp => resp.ok ? resp.json() : null)
                            .then(status => {
                                if (status) this.applyStatus(status);
                            })
                            .catch(() => {
                            });
                    }
                    if (this.logUrl) {
                        refreshLogs(this.logUrl, 'beetsImportLogText');
                    }
                },

                applyStatus(status) {
                    const prompted = status.state === 'needs_input' && this.state !== 'needs_input';
                    this.state = status.state;
                    this.statusPath = status.path || '';
                    this.statusAction = status.action || 'Importing';

                    const stdin = this.$refs.stdin;
                    if (prompted && (document.activeElement === document.body || document.activeElement === stdin)) {
                        this.$nextTick(() => stdin.focus());
                    }
                },

                async stop() {
                    try {
                        const payload = await post(this.stopUrl, {});
                        this.applyStatus(payload);
                        this.inputOk = !!payload.ok;
                        this.inputMessage = payload.ok ? '' : payload.message;
                    } catch (err) {
                        this.inputOk = false;
                        this.inputMessage = 'Could not stop: ' + err.message;
                    }
                },

                applyLines(lines) {
                    const target = this.$refs.log;
                    const follow = isFollowing(target);
                    target.innerHTML = lines.length ? lines.join('') : (this.live ? 'Running import…' : '(no import run yet)');
                    if (follow) target.scrollTop = target.scrollHeight;
                },

                onSse(event) {
                    try {
                        const payload = JSON.parse(event.detail.data);
                        this.applyStatus(payload);
                        this.applyLines(payload.lines || []);
                    } catch (err) {
                        // Malformed payload, next event will hopefully replace
                    }
                },

                async start() {
                    const input = this.$refs.path;
                    const path = input.value.trim();
                    if (!path || this.starting) return;

                    this.starting = true;
                    try {
                        const payload = await post(this.startUrl, {path, timid: this.$refs.timid.checked ? '1' : ''});
                        this.startOk = !!payload.ok;
                        this.startMessage = payload.ok ? '' : payload.message;
                        this.applyStatus(payload);
                        if (this.live) input.value = '';
                    } catch (err) {
                        this.startOk = false;
                        this.startMessage = 'Failed to start: ' + err.message;
                    } finally {
                        this.starting = false;
                    }
                },

                async sendInput() {
                    const input = this.$refs.stdin;
                    if (this.state !== 'needs_input') return;
                    const text = input.value;
                    input.value = '';
                    try {
                        const payload = await post(this.inputUrl, {text});
                        this.applyStatus(payload);
                        this.inputOk = !!payload.ok;
                        this.inputMessage = payload.ok ? '' : payload.message;
                        if (!payload.ok && !input.value) input.value = text;
                    } catch (err) {
                        // Not sent: give the text back (unless the user already started typing something else)
                        this.inputOk = false;
                        this.inputMessage = 'Could not send: ' + err.message;
                        if (!input.value) input.value = text;
                    }
                    input.focus();
                }
            };
        });

        Alpine.data('checkboxGroup', () => ({
            setAll(checked, skip = []) {
                this.$root.querySelectorAll('input[type="checkbox"]').forEach(cb => {
                    if (checked && skip.includes(cb.name)) return;
                    cb.checked = checked;
                });
            }
        }));
    });

    function copyLogs(button) {
        const el = document.getElementById(button.dataset.target);
        if (!el) return;
        const text = el.innerText;   // visible lines only (respects the level filter)
        const label = button.querySelector('.btn-label');

        const done = () => {
            if (!label) return;
            const orig = label.textContent;
            label.textContent = 'Copied';
            setTimeout(() => {
                label.textContent = orig;
            }, 2000);
        };

        bsnCommon.copyText(text, done);
    }


    const atBottom = el => el.scrollHeight - el.scrollTop - el.clientHeight < 20;
    const isFollowing = el => 'follow' in el.dataset ? el.dataset.follow === '1' : atBottom(el);

    const logRefreshes = new Map();

    async function refreshLogs(url, targetId) {
        const target = document.getElementById(targetId);
        if (!target || !url) return;
        if (logRefreshes.has(targetId)) {
            logRefreshes.get(targetId).again = true;
            return;
        }
        const state = {again: false};
        logRefreshes.set(targetId, state);
        try {
            const resp = await fetch(url, {credentials: 'same-origin'});
            if (!resp.ok) throw new Error('HTTP ' + resp.status);
            const payload = await resp.json();
            const lines = payload.lines || [];
            const follow = isFollowing(target);
            target.innerHTML = lines.length ? lines.join('') : '(no log output yet)';
            target.dataset.lines = lines.length;
            if (follow) target.scrollTop = target.scrollHeight;
        } catch (err) {
            target.textContent = 'Failed to load log: ' + err.message;
        } finally {
            logRefreshes.delete(targetId);
            if (state.again) refreshLogs(url, targetId);
        }
    }


    const SERVER_LOG_MAX_LINES = 2500;   // server keeps 2000, so resync from it when the page has drifted too far

    function handleServerLogSse(event) {
        const target = document.getElementById('serverLogText');
        if (!target) return;

        let batch;
        try {
            batch = JSON.parse(event.detail.data);
        } catch (err) {
            return;   // Malformed payload, Refresh should resync
        }
        if (!Array.isArray(batch) || !batch.length) return;

        const count = parseInt(target.dataset.lines) || 0;
        if (count >= SERVER_LOG_MAX_LINES || logRefreshes.has(target.id)) {
            refreshLogs(target.dataset.url, target.id);
            return;
        }

        const follow = isFollowing(target);
        if (count === 0) {
            target.innerHTML = batch.join('');
        } else {
            target.insertAdjacentHTML('beforeend', batch.join(''));
        }
        target.dataset.lines = count + batch.length;
        if (follow) target.scrollTop = target.scrollHeight;
    }

    // Podcast channel/episode status
    function formatBytes(bytes) {
        if (bytes >= 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
        if (bytes >= 1024) return Math.round(bytes / 1024) + ' KB';
        return bytes + ' B';
    }

    function applyPodcastStatus(data) {
        for (const [id, info] of Object.entries(data.channels || {})) {
            const badge = document.getElementById(`podcast-channel-status-${id}`);
            if (badge && (badge.dataset.status !== info.status || badge.dataset.label !== info.status_label)) {
                badge.textContent = info.status_label || info.status;
                badge.dataset.status = info.status;
                badge.dataset.label = info.status_label || info.status;
                badge.title = info.error_message || '';
                badge.classList.toggle('badge-red', info.status === 'error');
            }

            const sizeEl = document.getElementById(`podcast-channel-size-${id}`);
            if (sizeEl && info.storage_size !== undefined && sizeEl.textContent !== info.storage_size) {
                sizeEl.textContent = info.storage_size;
            }
        }

        for (const [id, info] of Object.entries(data.episodes || {})) {
            const badge = document.getElementById(`podcast-episode-status-${id}`);
            if (badge && badge.dataset.status !== info.status) {
                badge.textContent = info.status_label || info.status;
                badge.dataset.status = info.status;
                badge.dataset.label = info.status_label || info.status;
                badge.title = info.error_message || '';
                badge.classList.toggle('badge-red', info.status === 'error');

                const dl = document.getElementById(`podcast-episode-dl-${id}`);
                const cancel = document.getElementById(`podcast-episode-cancel-${id}`);
                const del = document.getElementById(`podcast-episode-del-${id}`);
                if (dl) dl.hidden = info.status === 'completed' || info.status === 'downloading';
                if (cancel) cancel.hidden = info.status !== 'downloading';
                if (del) del.hidden = info.status !== 'completed';

                const sizeEl = document.getElementById(`podcast-episode-size-${id}`);
                if (sizeEl && info.file_size) {
                    const sizeBadge = document.createElement('span');
                    sizeBadge.className = 'badge badge-limit';
                    sizeBadge.textContent = formatBytes(info.file_size);
                    sizeEl.replaceChildren(sizeBadge);
                }
            }

            const progressEl = document.getElementById(`podcast-episode-progress-${id}`);
            if (progressEl) {
                progressEl.hidden = info.status !== 'downloading';
                if (info.status === 'downloading') {
                    if (info.file_size) {
                        progressEl.max = info.file_size;
                        progressEl.value = info.bytes_downloaded || 0;
                    } else {
                        progressEl.removeAttribute('max');
                        progressEl.removeAttribute('value');
                    }
                }
            }
        }
    }

    function handlePodcastStatusSse(event) {
        try {
            applyPodcastStatus(JSON.parse(event.detail.data));
        } catch (err) {
            // Malformed payload, next event will hopefully replace
        }
    }


    async function syncPodcastStatuses() {
        try {
            const resp = await fetch('/admin/podcasts/status', {credentials: 'same-origin'});
            if (resp.ok) applyPodcastStatus(await resp.json());
        } catch (err) {
            // next SSE push will correct the view
        }
    }


    const adminDashboard = document.getElementById('adminDashboard');
    adminDashboard?.addEventListener('podcast-status', handlePodcastStatusSse);
    adminDashboard?.addEventListener('server-log', handleServerLogSse);

    document.body.addEventListener('htmx:after:settle', event => {
        for (const node of event.detail.newContent ?? []) {
            if (node.nodeType !== Node.ELEMENT_NODE) continue;
            const cards = node.matches('.notification-card') ? [node] : node.querySelectorAll('.notification-card');
            cards.forEach(card => Alpine.$data(card).sync?.());
        }
    });

    // Episodes lists are lazy-loaded htmx
    document.body.addEventListener('table:render', event => {
        if (!event.target.closest('.podcast-episodes')) return;
        syncPodcastStatuses();
    });

    // Beets config editor "last read at"

    function formatConfigTime(el) {
        const ms = parseInt(el.dataset.timestamp);
        el.textContent = isNaN(ms) ? '—' : new Date(ms).toLocaleTimeString();
    }

    onSwap('beetsConfigEditorWrap', () => {
        const footer = document.getElementById('beetsConfigFooter');
        if (footer) footer.querySelectorAll('.config-time').forEach(formatConfigTime);
    });

    // only fill the field when it's empty and discovery found exactly one device
    onSwap('jukebox-devices-list', target => {
        const input = document.getElementById('set-jukebox_hardware_device');
        const options = target.querySelectorAll('option');
        if (input && !input.value && options.length === 1) {
            input.value = options[0].value;
        }
    });

    // Clear feed URL box after successful subscribe
    onSwapSuccess('podcastChannels', () => document.getElementById('addPodcastForm')?.reset());

    bsnCommon.closeModalsOnSuccess({
        usersTable: [['createModal', 'createForm'], ['editModal', null]],
    });

    // Edit user forms, lazy-loaded
    onSwap('editModalBody', () => Alpine.store('modal').show('editModal'));

    // Import revert
    onSwap('albumModalBody', target => {
        if (target.childElementCount) Alpine.store('modal').show('albumModal');
    });
    onSwap('importHistory', () => Alpine.store('modal').hide('albumModal'));

    document.body.addEventListener('library-changed', () => Alpine.store('modal').hide('albumModal'));

    function useBeetsPathResult(target) {
        const results = document.getElementById('beetsImportPathResults');
        if (results) results.innerHTML = '';

        const input = document.getElementById('beetsImportPath');
        if (!input) return;

        const path = (target.dataset.path || '') + '/';
        input.value = path;
        input.focus();

        const url = input.getAttribute('hx-get');
        if (url && window.htmx) {
            htmx.ajax('GET', url, {source: input, target: '#beetsImportPathResults', values: {path}});
        }
    }

    // Events

    // Scrolling up pauses following and going back to bottom resumes it
    document.addEventListener('scroll', event => {
        const log = event.target;
        if (!log.dataset || !('follow' in log.dataset)) return;
        const follow = atBottom(log);
        log.dataset.follow = follow ? '1' : '0';
        document.querySelector(`[data-log-follow="${log.id}"]`).checked = follow;
    }, true);

    document.addEventListener('change', event => {
        const level = event.target.closest('[data-log-level]');
        const wrap = event.target.closest('[data-log-wrap]');
        const follow = event.target.closest('[data-log-follow]');
        if (follow) {
            const log = document.getElementById(follow.dataset.logFollow);
            log.dataset.follow = follow.checked ? '1' : '0';
            if (follow.checked) log.scrollTop = log.scrollHeight;
        } else if (level) {
            const log = document.getElementById(level.dataset.logLevel);
            if (level.value) log.dataset.level = level.value;
            else delete log.dataset.level;
            log.scrollTop = log.scrollHeight;
        } else if (wrap) {
            document.getElementById(wrap.dataset.logWrap)?.classList.toggle('log-nowrap', !wrap.checked);
        }
    });

    document.addEventListener('click', event => {
        const target = event.target.closest('[data-action]');
        if (!target) return;

        switch (target.dataset.action) {
            case 'copy-log':
                copyLogs(target);
                break;
            case 'use-beets-path-result':
                useBeetsPathResult(target);
                break;
        }
    });

    const beetsPathResults = document.getElementById('beetsImportPathResults');
    if (beetsPathResults) {
        beetsPathResults.addEventListener('mouseleave', () => {
            beetsPathResults.innerHTML = '';
        });
    }

    document.addEventListener('change', event => {
        if (event.target.id === 'set-jukebox_backend') {
            const deviceInput = document.getElementById('set-jukebox_hardware_device');
            if (deviceInput && deviceInput.value) deviceInput.value = '';

            const datalist = document.getElementById('jukebox-devices-list');
            if (datalist) datalist.innerHTML = '';

            const result = document.getElementById('test-result-jukebox_hardware_device');
            if (result) {
                result.className = 'test-result';
                result.textContent = '';
            }
        }
    });


    // Roughly same input validation as the server does, just to know "this'll get rejected" or not
    function looksLikeIpOrCidr(s) {
        const ipv4 = /^(\d{1,3})(\.\d{1,3}){3}(\/\d{1,2})?$/;
        if (ipv4.test(s)) {
            return s.split('/')[0].split('.').every(o => Number(o) >= 0 && Number(o) <= 255);
        }
        return s.includes(':') && /^[0-9a-fA-F:]+(\/\d{1,3})?$/.test(s);
    }

    // IPv4/IPv6 text -> {bits, n}, null if unparsable
    function parseIp(s) {
        if (!s.includes(':')) {
            const octets = s.split('.');
            if (octets.length !== 4 || !octets.every(o => /^\d{1,3}$/.test(o) && Number(o) <= 255)) return null;
            return {bits: 32, n: octets.reduce((acc, o) => (acc << 8n) | BigInt(o), 0n)};
        }
        const halves = s.split('::');
        if (halves.length > 2) return null;
        const head = halves[0] ? halves[0].split(':') : [];
        const tail = halves.length === 2 && halves[1] ? halves[1].split(':') : [];
        const fill = 8 - head.length - tail.length;
        if (halves.length === 1 ? fill !== 0 : fill < 1) return null;   // '::' stands for at least one group
        const groups = [...head, ...Array(Math.max(fill, 0)).fill('0'), ...tail];
        if (!groups.every(g => /^[0-9a-f]{1,4}$/i.test(g))) return null;
        return {bits: 128, n: groups.reduce((acc, g) => (acc << 16n) | BigInt(parseInt(g, 16)), 0n)};
    }

    // Is the IP inside the entry (a single address or a CIDR range)?
    function entryCovers(entry, ip) {
        const [addr, prefixStr] = entry.split('/');
        const net = parseIp(addr), client = parseIp(ip);
        if (!net || !client || net.bits !== client.bits) return false;
        const prefix = prefixStr === undefined ? net.bits : Number(prefixStr);
        if (prefix > net.bits) return false;
        const shift = BigInt(net.bits - prefix);
        return (net.n >> shift) === (client.n >> shift);
    }

    // Warn before adding the first whitelist entry/entries if current IP not in there
    document.addEventListener('submit', event => {
        const form = event.target.closest('form.ip-add-form[data-list-type="whitelist"][data-first-entry="true"]');
        if (!form) return;

        const ipInput = form.querySelector('input[name="ip"]');
        const raw = ipInput ? ipInput.value : '';
        const clientIp = form.dataset.clientIp || '';

        const entries = raw.split(',').map(s => s.trim()).filter(Boolean).filter(looksLikeIpOrCidr);
        if (entries.length === 0) return;          // garbage, let server reject it
        if (entries.some(e => entryCovers(e, clientIp))) return;    // current IP is inside one of the entries: no problemo

        event.preventDefault();
        event.stopPropagation();   // Keep htmx from sending the unconfirmed submit
        const listed = entries.map(e => `'${e}'`).join(', ');
        Alpine.store('modal').confirm(
            `Warning: Your current IP (${clientIp || 'unknown'}) is NOT covered by ${listed}. ` +
            `\n\nAccess will be restricted to ${entries.length === 1 ? "that IP" : "these IPs"} and the current IP will lose access immediately.\n\nContinue?`
        ).then(ok => {
            if (ok) htmx.trigger(form, 'confirmed');
        });
    }, true);

    // Init


    document.querySelectorAll('.config-time').forEach(formatConfigTime);

    // Tab key insert a tab instead of moving focus
    document.addEventListener('keydown', event => {
        const editor = event.target.closest('.code-editor');
        if (!editor || event.key !== 'Tab' || editor.readOnly) return;
        event.preventDefault();
        const start = editor.selectionStart, end = editor.selectionEnd;
        editor.value = editor.value.slice(0, start) + '  ' + editor.value.slice(end);
        editor.selectionStart = editor.selectionEnd = start + 2;
        editor.dispatchEvent(new Event('input', {bubbles: true}));
    });
})();
