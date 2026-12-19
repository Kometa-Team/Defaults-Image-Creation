let loadingStudioPage = false;
let studioPage = new AbortController();

function showBusy(control) {
    if (!control) return () => {};
    let spinner = control.querySelector('.preview-spinner');
    const created = !spinner;
    if (created) {
        spinner = document.createElement('span');
        spinner.className = 'preview-spinner';
        spinner.setAttribute('aria-hidden', 'true');
        control.append(spinner);
    }
    const disabled = control instanceof HTMLButtonElement ? control.disabled : null;
    const previousBusy = control.getAttribute('aria-busy');
    control.setAttribute('aria-busy', 'true');
    if (disabled !== null) control.disabled = true;
    spinner.hidden = false;
    return () => {
        if (created) spinner.remove();
        else spinner.hidden = true;
        if (disabled !== null) control.disabled = disabled;
        if (previousBusy === null) control.removeAttribute('aria-busy');
        else control.setAttribute('aria-busy', previousBusy);
    };
}

function ordinaryClick(event) {
    return event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey;
}

function actionStatus(container, message) {
    let status = container.querySelector('[data-form-progress-status], [data-studio-request-status]');
    if (!status) {
        status = document.createElement('p');
        status.className = 'small muted studio-action-status';
        status.setAttribute('role', 'status');
        status.dataset.studioRequestStatus = '';
        container.append(status);
    }
    status.textContent = message;
}


// Fetch while the current page stays active so Safari can keep animating.
async function loadStudioPage(url, options = {}, {formResponse = false} = {}) {
    loadingStudioPage = true;
    try {
        const response = await fetch(url, {...options, headers: {Accept: 'text/html'}});
        if (!response.ok && !formResponse) throw new Error('Studio page unavailable');
        const target = new URL(response.url);
        if (target.origin !== window.location.origin) throw new Error('Unexpected Studio destination');
        const next = new DOMParser().parseFromString(await response.text(), 'text/html');
        const main = next.querySelector('main[data-studio-page]');
        if (!main && response.redirected) {
            window.location.assign(target.href);
            return;
        }
        if (!main) throw new Error('Studio page unavailable');
        // Replies from POST-only endpoints need a reloadable gallery or queue URL.
        const pageUrl = formResponse && !response.redirected ? window.location.href : target.href;
        const pushHistory = pageUrl !== window.location.href || (formResponse && response.ok);
        const invalidReason = main.querySelector('[data-review-decision] textarea[aria-invalid="true"]');
        const scrollToTop = pushHistory || (formResponse && !invalidReason);
        const header = document.querySelector('body > header');
        const nextHeader = next.querySelector('body > header');
        if (header && nextHeader && !header.isEqualNode(nextHeader)) header.replaceWith(nextHeader);
        studioPage.abort();
        studioPage = new AbortController();
        document.querySelector('main').replaceWith(main);
        document.title = next.title;
        if (pushHistory) window.history.pushState(null, '', pageUrl);
        initializeStudioPage();
        if (scrollToTop) window.scrollTo(0, 0);
        const heading = main.querySelector('h1');
        if (invalidReason) invalidReason.focus();
        else if (heading) {
            heading.tabIndex = -1;
            heading.focus({preventScroll: true});
        }
    } finally {
        loadingStudioPage = false;
    }
}

window.addEventListener('popstate', () => window.location.reload());

function initializeStudioPage() {
    const {signal} = studioPage;
    const eraProcessing = document.querySelector('[data-era-processing]');
    if (eraProcessing) {
        const refresh = async () => {
            if (signal.aborted || !eraProcessing.isConnected) return;
            if (loadingStudioPage) {
                setTimeout(refresh, 3000);
                return;
            }
            try {
                await loadStudioPage(window.location.href);
            } catch {
                if (!signal.aborted) setTimeout(refresh, 5000);
            }
        };
        setTimeout(refresh, 3000);
    }
    for (const name of document.querySelectorAll('[data-logo-filename]')) {
        const upload = name.form.elements.source;
        let suggestion = name.value;
        upload.addEventListener('change', () => {
            const file = upload.files[0];
            if (file && (!name.value.trim() || name.value === suggestion)) {
                const stem = file.name.replace(/[.]png$/i, '').trim();
                suggestion = (name.hasAttribute('data-uppercase-caption') ? stem.toUpperCase() : stem)
                    .slice(0, name.maxLength);
                name.value = suggestion;
            }
        }, {signal});
    }

    for (const select of document.querySelectorAll('[data-series-mode]')) {
        const update = () => {
            const single = select.value === 'single';
            for (const [selector, hidden] of [['[data-series-single]', !single], ['[data-series-range]', single]]) {
                const section = select.form.querySelector(selector);
                section.hidden = hidden;
                for (const input of section.querySelectorAll('input')) {
                    input.disabled = hidden;
                    input.required = !hidden;
                }
            }
        };
        select.addEventListener('change', update, {signal});
        update();
    }

    for (const select of document.querySelectorAll('[data-award-layout]')) {
        const label = select.form.querySelector('[data-award-year]');
        const year = label.querySelector('input');
        const update = () => {
            const needsYear = select.value === 'year';
            label.hidden = !needsYear;
            year.disabled = !needsYear;
            year.required = needsYear;
        };
        select.addEventListener('change', update, {signal});
        update();
    }

    for (const select of document.querySelectorAll('[data-logo-color-exception]')) {
        const warning = select.form.querySelector('[data-logo-color-warning]');
        const showWarning = () => { warning.hidden = select.value !== 'original'; };
        select.addEventListener('change', showWarning, {signal});
        showWarning();
    }

    for (const control of document.querySelectorAll('[data-poster-color]')) {
        const hex = control.querySelector('[data-background-hex]');
        const swatch = control.querySelector('input[type="color"]');
        const rgb = control.querySelector('[data-rgb]');
        const eyedropper = control.querySelector('[data-eyedropper]');
        const error = control.querySelector('[data-color-error]');

        function showColor() {
            error.hidden = true;
            if (!/^#[0-9a-f]{6}$/i.test(hex.value)) {
                rgb.textContent = '—';
                return;
            }
            swatch.value = hex.value.toLowerCase();
            const channels = hex.value.slice(1).match(/../g).map(channel => Number.parseInt(channel, 16));
            rgb.textContent = channels.join(', ');
        }

        function setColor(value) {
            hex.value = value.toUpperCase();
            showColor();
        }

        control.querySelector('[data-color-swatch]').hidden = false;
        control.querySelector('[data-rgb-field]').hidden = false;
        hex.addEventListener('input', showColor);
        swatch.addEventListener('input', () => setColor(swatch.value));
        showColor();
        if (typeof window.EyeDropper === 'function') {
            eyedropper.hidden = false;
            eyedropper.addEventListener('click', async () => {
                try {
                    const color = await new window.EyeDropper().open();
                    setColor(color.sRGBHex);
                } catch (error) {
                    if (error.name !== 'AbortError') {
                        error.textContent = 'Eyedropper unavailable. Use the color picker or HEX field.';
                        error.hidden = false;
                    }
                }
            });
        }
    }

    for (const link of document.querySelectorAll('[data-source-dialog]')) {
        const dialog = document.getElementById(link.dataset.sourceDialog);
        if (!dialog || typeof dialog.showModal !== 'function') continue;
        link.addEventListener('click', event => {
            if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            const title = link.dataset.previewTitle || 'Artwork';
            const image = dialog.querySelector('img');
            dialog.querySelector('h2').textContent = title;
            image.alt = title;
            image.src = link.href;
            dialog.showModal();
        });
    }

    for (const figure of document.querySelectorAll('[data-companion-preview]')) {
        const link = figure.querySelector('a');
        const image = link.querySelector('img');
        const retry = figure.querySelector('[data-preview-retry]');
        const status = retry.querySelector('[role="status"]');
        const button = retry.querySelector('button');
        let stopRetry = () => {};
        function unavailable() {
            link.hidden = true;
            retry.hidden = false;
            status.textContent = 'Preview unavailable.';
            stopRetry();
        }
        image.addEventListener('error', unavailable);
        image.addEventListener('load', () => {
            link.hidden = false;
            retry.hidden = true;
            stopRetry();
        });
        if (image.complete && !image.naturalWidth) unavailable();
        button.addEventListener('click', () => {
            stopRetry = showBusy(button);
            status.textContent = 'Retrying preview…';
            const url = new URL(link.href);
            url.searchParams.set('retry', String(Date.now()));
            image.loading = 'eager';
            image.src = url.href;
        });
    }

    for (const form of document.querySelectorAll('[data-generate-preview]')) {
        const button = form.querySelector('button');
        const status = form.querySelector('[data-preview-status]');
        const error = form.querySelector('[data-preview-error]');
        async function generatePreview() {
            if (loadingStudioPage || !form.isConnected) return;
            const body = new FormData(form);
            error.hidden = true;
            status.hidden = false;
            button.hidden = true;
            try {
                await loadStudioPage(form.action, {method: 'POST', body});
            } catch {
                button.hidden = false;
                button.textContent = 'Retry preview';
                status.hidden = true;
                error.hidden = false;
            }
        }

        form.addEventListener('submit', event => {
            event.preventDefault();
            void generatePreview();
        });
        if (form.hasAttribute('data-auto-preview')) queueMicrotask(() => void generatePreview());
    }
    for (const input of document.querySelectorAll('[data-uppercase-caption]')) {
        function uppercaseCaption() {
            const original = input.value;
            const uppercase = original.toUpperCase();
            if (original === uppercase) return;
            const start = original.slice(0, input.selectionStart).toUpperCase().length;
            const end = original.slice(0, input.selectionEnd).toUpperCase().length;
            input.value = uppercase;
            input.setSelectionRange(start, end);
        }

        input.addEventListener('input', event => {
            if (!event.isComposing) uppercaseCaption();
        });
        input.addEventListener('compositionend', uppercaseCaption);
    }
    for (const image of document.querySelectorAll('[data-gallery-thumbnail]')) {
        function showUnavailable() {
            image.hidden = true;
            image.nextElementSibling.hidden = false;
        }
        image.addEventListener('error', showUnavailable);
        if (image.complete && image.currentSrc && !image.naturalWidth) showUnavailable();
    }

    for (const form of document.querySelectorAll('[data-poster-search]')) {
        const status = document.querySelector('[data-gallery-status]');
        const button = form.querySelector('button');
        const pageSize = form.elements.per_page;
        pageSize.addEventListener('change', () => form.requestSubmit(button));
        form.addEventListener('submit', async event => {
            event.preventDefault();
            if (loadingStudioPage) return;
            const url = new URL(form.getAttribute('action') || window.location.href, window.location.href);
            url.search = new URLSearchParams(new FormData(form)).toString();
            const stopBusy = showBusy(button);
            pageSize.disabled = true;
            status.textContent = 'Loading posters…';
            try {
                await loadStudioPage(url.href);
            } catch {
                stopBusy();
                pageSize.disabled = false;
                status.textContent = 'Could not load posters. Try again.';
            }
        });
    }

    for (const notice of document.querySelectorAll('[data-caption-status]')) {
        const status = notice.querySelector('[data-translation-message]');
        const fields = notice.querySelector('[data-translation-fields]');
        const pending = notice.querySelector('[data-translation-pending]');
        let checking = false;
        const timer = window.setInterval(async () => {
            if (document.hidden || checking) return;
            checking = true;
            try {
                const response = await fetch(notice.dataset.captionStatus, {redirect: 'error'});
                if (!response.ok) return;
                const result = await response.json();
                const missing = result.state === 'missing';
                fields.hidden = !missing;
                if (missing) {
                    notice.querySelector('[data-translation-key]').textContent = result.key;
                    notice.querySelector('[data-translation-value]').textContent = result.value;
                }
                const ready = result.state === 'ready';
                const message = ready ? 'Translation found. This caption is eligible for publication.' :
                    missing ? 'TRANSLATION NOT FOUND' : result.message;
                if (status.textContent !== message) status.textContent = message;
                if (ready || result.state === 'invalid') {
                    pending.hidden = true;
                    window.clearInterval(timer);
                }
            } catch {
                // Keep the last status visible and retry on the next interval.
            } finally {
                checking = false;
            }
        }, 60_000);
        signal.addEventListener('abort', () => window.clearInterval(timer), {once: true});
    }

    for (const details of document.querySelectorAll('.publication-inline-preview')) {
        const showImages = () => {
            if (!details.open) return;
            for (const img of details.querySelectorAll('[data-review-src]')) {
                img.src = img.dataset.reviewSrc;
                img.removeAttribute('data-review-src');
            }
        };
        details.addEventListener('toggle', showImages, {signal});
        showImages();
    }

    for (const form of document.querySelectorAll('[data-submission-select], [data-publication-select], [data-bulk-review-select]')) {
        const boxes = [...form.elements].filter(input => input.type === "checkbox" && input.name && input.name !== "approve_selection");
        const approvalBoxes = [...form.elements].filter(input => input.name === "approve_selection");
        const reviewedCount = form.querySelector('[data-reviewed-count]');
        const clearReviewed = form.querySelector('[data-clear-reviewed]');
        const selectAll = form.querySelector('[data-select-all] input');
        const count = form.querySelector('[data-submission-count]');
        if (!selectAll || !count) continue;
        const actions = form.querySelectorAll('button[name="operation"], button[name="scope"][value="selected"], button[name="approval"]');
        const available = () => boxes.filter(box => !box.closest('[data-review-row]')?.hidden);
        function update() {
            const visible = available();
            const selected = visible.filter(box => box.checked).length;
            selectAll.checked = selected > 0 && selected === visible.length;
            selectAll.indeterminate = selected > 0 && selected < visible.length;
            count.textContent = selected + ' selected';
            const reviewed = approvalBoxes.filter(box => box.checked).length;
            if (reviewedCount) reviewedCount.textContent = reviewed + ' reviewed for approval across the queue';
            if (clearReviewed) clearReviewed.hidden = reviewed === 0;
            for (const box of approvalBoxes) {
                box.closest('[data-review-row]').querySelector('[data-reviewed-badge]').hidden = !box.checked;
            }
            for (const button of actions) button.disabled = button.hasAttribute('data-approve-reviewed') ? reviewed === 0 : selected === 0;
        }
        selectAll.closest('label').hidden = false;
        const clearOtherDecision = box => {
            if (!box.checked || !form.hasAttribute('data-bulk-review-select')) return;
            const otherName = box.name === 'review_selection' ? 'approve_selection' : 'review_selection';
            const other = box.closest('[data-review-row]').querySelector('input[name="' + otherName + '"]');
            if (other) other.checked = false;
        };
        selectAll.addEventListener('change', () => {
            for (const box of available()) {
                box.checked = selectAll.checked;
                clearOtherDecision(box);
            }
            update();
        });
        for (const box of [...boxes, ...approvalBoxes]) box.addEventListener('change', () => {
            clearOtherDecision(box);
            update();
        });
        clearReviewed?.addEventListener('click', () => {
            for (const box of approvalBoxes) box.checked = false;
            update();
        });
        update();
    }

    const reviewFilters = document.querySelector('[data-publication-review-filters]');
    if (reviewFilters) {
        const search = reviewFilters.querySelector('[data-review-search]');
        const action = reviewFilters.querySelector('[data-review-action]');
        const filterCount = reviewFilters.querySelector('[data-review-filter-count]');
        const visibleCount = document.querySelector('[data-review-visible-count]');
        const rows = [...document.querySelectorAll('[data-review-row]')];
        const filter = () => {
            const query = search.value.trim().toLowerCase();
            for (const row of rows) {
                row.hidden = (action.value !== 'all' && row.dataset.action !== action.value)
                    || !row.dataset.reviewText.toLowerCase().includes(query);
                if (row.hidden) {
                    const box = row.querySelector('input[name="review_selection"]');
                    if (box && box.checked) {
                        box.checked = false;
                        box.dispatchEvent(new Event('change'));
                    }
                }
            }
            filterCount.textContent = rows.filter(row => !row.hidden).length + ' matching';
            const available = rows.filter(row => !row.hidden)
                .flatMap(row => [...row.querySelectorAll('input[name="review_selection"]')]);
            if (visibleCount) visibleCount.textContent = available.length;
            // Recalculate visible selection after all rows have changed.
            document.querySelector('input[name="review_selection"]')?.dispatchEvent(new Event('change'));
        };
        reviewFilters.hidden = false;
        search.addEventListener('input', filter, {signal});
        action.addEventListener('change', filter, {signal});
        filter();
    }

    for (const result of document.querySelectorAll('[data-clear-delete-selection]')) {
        try { sessionStorage.removeItem(result.dataset.clearDeleteSelection); } catch { /* Current-page selection works without storage. */ }
    }
    for (const form of document.querySelectorAll('[data-delete-gallery]')) {
        const {selectionKey, selectionLimit} = form.dataset;
        const boxes = Array.from(form.querySelectorAll('input[name="target"]'));
        const clear = form.querySelector('[data-delete-clear]');
        const count = form.querySelector('[data-delete-count]');
        const path = value => value.slice(41);
        let selected = new Map();
        try {
            const saved = JSON.parse(sessionStorage.getItem(selectionKey) || '[]');
            if (Array.isArray(saved)) {
                selected = new Map(saved.filter(value => typeof value === 'string' && /^[a-f0-9]{40}:/.test(value))
                    .slice(0, Number(selectionLimit)).map(value => [path(value), value]));
            }
        } catch { /* Selection still works on this page. */ }

        function update(message = '') {
            for (const box of boxes) box.checked = selected.get(path(box.value)) === box.value;
            clear.hidden = !selected.size;
            count.textContent = message || selected.size + ' selected across gallery pages';
            try { sessionStorage.setItem(selectionKey, JSON.stringify([...selected.values()])); } catch { /* Optional browser persistence. */ }
        }

        for (const box of boxes) {
            const destination = path(box.value);
            if (selected.has(destination) && selected.get(destination) !== box.value) selected.delete(destination);
            box.addEventListener('change', () => {
                if (!box.checked) selected.delete(destination);
                else if (selected.size >= Number(selectionLimit)) {
                    update('Select up to ' + selectionLimit + ' posters at a time.');
                    return;
                } else selected.set(destination, box.value);
                update();
            });
        }
        clear.addEventListener('click', () => { selected.clear(); update(); });
        form.addEventListener('submit', event => {
            if (!selected.size) {
                event.preventDefault();
                update('Select at least one poster.');
                return;
            }
            for (const input of form.querySelectorAll('[data-off-page-target]')) input.remove();
            const visible = new Set(boxes.filter(box => box.checked).map(box => box.value));
            for (const value of selected.values()) {
                if (visible.has(value)) continue;
                const input = document.createElement('input');
                input.type = 'hidden';
                input.name = 'target';
                input.value = value;
                input.dataset.offPageTarget = '';
                form.append(input);
            }
        });
        update();
    }

    for (const form of document.querySelectorAll('[data-review-decision]')) {
        const reason = form.elements.reason;
        if (!reason) continue;
        const error = form.querySelector('[data-review-error]');
        reason.addEventListener('input', () => {
            error.hidden = true;
            reason.removeAttribute('aria-invalid');
        });
        form.addEventListener('submit', event => {
            const decision = event.submitter?.value;
            if (['changes_requested', 'rejected'].includes(decision) && !reason.value.trim()) {
                event.preventDefault();
                error.textContent = 'A reason is required for Request changes or Reject.';
                error.hidden = false;
                reason.setAttribute('aria-invalid', 'true');
                reason.focus();
            }
        });
    }

    for (const form of document.querySelectorAll('[data-replace-form]')) {
        const caption = form.elements.caption;
        const genreDestination = form.querySelector('[data-genre-destination]');
        const customPlaylist = form.querySelector('[data-custom-playlist]');
        const customCaption = form.elements.custom_caption;
        const playlistDestination = form.querySelector('[data-playlist-destination]');
        const choice = form.querySelector('[data-filename-choice]');
        const action = form.elements.filename_action;
        const filename = form.elements.new_filename;
        const reset = form.querySelector('[data-replace-reset]');
        const save = form.querySelector('button[type="submit"], .actions button');
        const status = form.querySelector('[data-replace-status]');
        const error = form.querySelector('[data-replace-error]');
        let suggestion = '';
        let lastCaption = caption?.value.trim().toUpperCase() ?? '';

        function titleCaseStem(stem) {
            return stem.replace(/(^|[\s(-])[\p{L}\p{Nl}\p{No}]/gu, match => match.toUpperCase()).normalize('NFC');
        }

        function filenameStem(text) {
            const uppercase = text.toUpperCase().normalize('NFC');
            const lowercase = uppercase.toLowerCase().normalize('NFC');
            return lowercase.toUpperCase().normalize('NFC') === uppercase
                ? titleCaseStem(lowercase)
                : uppercase;
        }

        function updateFilename() {
            if (!caption) return;
            const text = caption.value.trim();
            if (genreDestination) {
                const {originalCaption, originalPath} = genreDestination.dataset;
                const uppercase = text.toUpperCase().normalize('NFC');
                genreDestination.textContent = !text || uppercase === originalCaption
                    ? originalPath : 'genre/' + filenameStem(text) + '.jpg';
                return;
            }
            if (!customPlaylist) return;
            const usingCustom = text === 'other';
            customPlaylist.hidden = !usingCustom;
            customCaption.disabled = !usingCustom;
            customCaption.required = usingCustom;
            const customText = customCaption.value.trim();
            playlistDestination.textContent = customText
                ? 'playlist/' + titleCaseStem(playlistDestination.dataset.playlistBase + ' (' + filenameStem(customText) + ')') + '.jpg'
                : '';
            const changed = !usingCustom && text && text.toUpperCase() !== choice.dataset.originalCaption.trim().toUpperCase();
            choice.hidden = !changed;
            action.disabled = !changed;
            action.required = Boolean(changed);
            const adding = changed && action.value === 'new';
            filename.disabled = !adding;
            filename.required = Boolean(adding);
            for (const node of choice.querySelectorAll('[data-new-filename]')) node.hidden = !adding;
            choice.querySelector('[data-keep-filename]').hidden = action.value !== 'keep';

            const next = playlistDestination.dataset.playlistBase + ' (' + filenameStem(text) + ').jpg';
            if (adding && (!filename.value || filename.value === suggestion)) {
                filename.value = next;
                suggestion = next;
            }
        }

        let stopBusy = () => {};
        function busy(control, message) {
            form.setAttribute('aria-busy', 'true');
            const saveWasDisabled = save.disabled;
            const restore = showBusy(control);
            save.disabled = true;
            stopBusy = () => {
                restore();
                save.disabled = saveWasDisabled;
            };
            status.textContent = message;
        }

        function clearBusy() {
            form.removeAttribute('aria-busy');
            stopBusy();
            stopBusy = () => {};
            status.textContent = '';
        }

        function updateCaptionChoice() {
            const value = caption.value.trim().toUpperCase();
            if (value !== lastCaption) {
                if (action) action.value = '';
                lastCaption = value;
            }
            updateFilename();
        }

        caption?.addEventListener('input', updateCaptionChoice);
        caption?.addEventListener('change', updateCaptionChoice);
        customCaption?.addEventListener('input', updateFilename);
        action?.addEventListener('change', updateFilename);
        form.addEventListener('submit', async event => {
            event.preventDefault();
            if (loadingStudioPage || form.hasAttribute('aria-busy')) return;
            const body = new FormData(form);
            error.hidden = true;
            error.textContent = '';
            busy(save, 'Saving draft…');
            loadingStudioPage = true;
            try {
                const response = await fetch(form.action, {
                    method: 'POST', headers: {Accept: 'application/json'}, body, redirect: 'error',
                });
                const result = response.headers.get('Content-Type')?.includes('application/json')
                    ? await response.json() : {};
                if (response.status === 201 && result.location) {
                    try {
                        await loadStudioPage(result.location);
                    } catch {
                        window.location.assign(result.location);
                    }
                    return;
                }
                const messages = {
                    400: 'Your form session expired. Keep a copy of your edits before reloading.',
                    401: 'Your sign-in expired. Keep a copy of your edits before signing in again.',
                    403: 'This account cannot save this submission.',
                    413: 'The upload is too large. Choose a PNG up to 8 MiB.',
                    429: 'Membership verification is temporarily rate limited. Wait and retry.',
                    503: 'Studio is temporarily unavailable. Try again shortly.',
                };
                error.textContent = result.error || messages[response.status] ||
                    'Studio could not confirm the save. Check Submissions in another tab before retrying.';
            } catch {
                error.textContent = 'Studio could not confirm the save. Check Submissions in another tab before retrying.';
            }
            loadingStudioPage = false;
            clearBusy();
            error.hidden = false;
        });
        reset?.addEventListener('click', async event => {
            if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            if (loadingStudioPage || form.hasAttribute('aria-busy')) return;
            busy(reset, 'Restoring original settings…');
            try {
                await loadStudioPage(reset.href);
            } catch {
                clearBusy();
                error.textContent = 'Could not restore original settings. Your edits are still here.';
                error.hidden = false;
            }
        });
        window.addEventListener('pageshow', () => {
            clearBusy();
            updateFilename();
        }, {signal});
        updateFilename();
    }
}

document.addEventListener('click', async event => {
    if (event.defaultPrevented || !ordinaryClick(event)) return;
    const link = event.target.closest('main[data-studio-page] a[href], .studio-header a[href]');
    if (!link || link.hasAttribute('download') || link.hasAttribute('data-source-dialog')
            || (link.target && link.target !== '_self')) return;
    const url = new URL(link.href);
    if (url.origin !== window.location.origin || (url.hash && url.pathname === location.pathname
            && url.search === location.search)) return;
    event.preventDefault();
    if (loadingStudioPage) return;
    const stopBusy = showBusy(link);
    const galleryStatus = link.hasAttribute('data-category-loading') ? '[data-category-status]'
        : link.hasAttribute('data-gallery-page') ? '[data-gallery-status]' : null;
    const status = galleryStatus && document.querySelector(galleryStatus);
    if (status) status.textContent = 'Loading posters…';
    try {
        await loadStudioPage(url.href);
    } catch {
        const message = 'Could not load the page. Try again.';
        if (status) status.textContent = message;
        else actionStatus(link.parentElement, message);
    } finally {
        stopBusy();
    }
});

document.addEventListener('submit', async event => {
    const form = event.target;
    if (event.defaultPrevented || !form.closest('main[data-studio-page], .studio-header')
            || form.method.toLowerCase() === 'dialog') return;
    const button = event.submitter;
    const url = new URL(button?.hasAttribute('formaction') ? button.formAction : form.action);
    if (url.origin !== window.location.origin) return;
    event.preventDefault();
    if (loadingStudioPage) return;
    const body = button ? new FormData(form, button) : new FormData(form);
    const method = (button?.hasAttribute('formmethod') ? button.formMethod : form.method).toUpperCase();
    const control = button || form.querySelector('button:not([type="button"]):not([disabled])');
    const stopBusy = showBusy(control);
    actionStatus(form, form.dataset.formProgress || 'Working…');
    try {
        if (method === 'GET') {
            url.search = new URLSearchParams(body).toString();
            await loadStudioPage(url.href);
        } else {
            const data = form.enctype === 'multipart/form-data' ? body : new URLSearchParams(body);
            await loadStudioPage(url.href, {method, body: data}, {formResponse: true});
        }
    } catch {
        actionStatus(form, method === 'GET' ? 'Could not load the page. Try again.'
            : 'Studio could not confirm the request. Check Submissions before retrying.');
    } finally {
        stopBusy();
    }
});

initializeStudioPage();
