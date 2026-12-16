for (const control of document.querySelectorAll('[data-poster-color]')) {
    const hex = control.querySelector('[name="background"]');
    const swatch = control.querySelector('input[type="color"]');
    const rgb = control.querySelector('[data-rgb]');
    const eyedropper = control.querySelector('[data-eyedropper]');

    function showColor() {
        if (!/^#[0-9a-f]{6}$/i.test(hex.value)) {
            rgb.textContent = '';
            return;
        }
        swatch.value = hex.value.toLowerCase();
        const channels = hex.value.slice(1).match(/../g).map(channel => Number.parseInt(channel, 16));
        rgb.textContent = `RGB ${channels.join(', ')}`;
    }

    function setColor(value) {
        hex.value = value.toUpperCase();
        showColor();
    }

    control.querySelector('[data-color-swatch]').hidden = false;
    rgb.hidden = false;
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
                    rgb.textContent = 'Eyedropper unavailable. Use the color picker or HEX field.';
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

for (const form of document.querySelectorAll('[data-generate-preview]')) {
    const button = form.querySelector('button');
    const status = form.querySelector('[data-preview-status]');
    form.addEventListener('submit', event => {
        if (button.disabled) {
            event.preventDefault();
            return;
        }
        status.hidden = false;
        button.disabled = true;
    });
    window.addEventListener('pageshow', () => {
        button.disabled = false;
        status.hidden = true;
    });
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
const categoryLinks = [...document.querySelectorAll('[data-category-loading]')];
const categoryStatus = document.querySelector('[data-category-status]');
for (const link of categoryLinks) {
    link.addEventListener('click', event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        if (categoryLinks.some(category => category.hasAttribute('aria-busy'))) {
            event.preventDefault();
            return;
        }
        link.setAttribute('aria-busy', 'true');
        link.querySelector('.preview-spinner').hidden = false;
        categoryStatus.textContent = `Loading ${link.textContent.trim()} posters…`;
    });
}
if (categoryStatus) {
    window.addEventListener('pageshow', () => {
        categoryStatus.textContent = '';
        for (const link of categoryLinks) {
            link.removeAttribute('aria-busy');
            link.querySelector('.preview-spinner').hidden = true;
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
}
