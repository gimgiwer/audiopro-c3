'use strict';

const $ = id => document.getElementById(id);
const result = $('result');
const key = $('key');
const security = $('security');
const scan = $('scan');
const join = $('join');
const list = $('networks');
const show = text => { result.textContent = text; };

security.addEventListener('change', () => {
    key.disabled = security.value === 'none';
    if (key.disabled) key.value = '';
});

scan.addEventListener('click', async () => {
    scan.disabled = true;
    show('Finding networks…');
    try {
        const response = await fetch('/setup-api?scan', { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok || !data.ok) throw new Error();
        list.replaceChildren();
        for (const ssid of data.networks) {
            const option = document.createElement('option');
            option.value = ssid;
            list.append(option);
        }
        show(data.networks.length ? 'Select a network or type its name.' : 'No networks found. Type the name if you know it.');
    } catch {
        show('The scan did not finish. You can type the network name.');
    } finally {
        scan.disabled = false;
    }
});

$('setup').addEventListener('submit', async event => {
    event.preventDefault();
    join.disabled = true;
    show('Saving Wi-Fi settings…');
    const body = new URLSearchParams({
        ssid: $('ssid').value,
        security: security.value,
        key: security.value === 'none' ? '' : key.value
    });
    try {
        const response = await fetch('/setup-api?connect', {
            method: 'POST',
            headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-C3-Setup': '1' },
            body,
            cache: 'no-store'
        });
        const data = await response.json();
        if (!response.ok || !data.ok) {
            show(data.error || 'Could not save Wi-Fi settings.');
            return;
        }
        key.value = '';
        show('Settings saved. Reconnect your phone to your home Wi-Fi when the setup network closes.');
    } catch {
        key.value = '';
        show('Connection to the setup page ended. If the C3 does not connect, rejoin its setup Wi-Fi when it returns.');
    } finally {
        join.disabled = false;
    }
});
