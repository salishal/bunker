(function () {
    'use strict';

    function parseInitialState() {
        const el = document.getElementById('initial-state');
        if (!el) return null;
        try {
            return JSON.parse(el.textContent);
        } catch (err) {
            console.error('Не удалось разобрать начальное состояние', err);
            return null;
        }
    }

    function appendChildren(node, children) {
        for (const child of children) {
            if (child === null || child === undefined || child === false) continue;
            if (Array.isArray(child)) {
                appendChildren(node, child);
            } else if (child instanceof Node) {
                node.appendChild(child);
            } else {
                node.appendChild(document.createTextNode(String(child)));
            }
        }
    }

    function h(tag, attrs, ...children) {
        const node = document.createElement(tag);
        if (attrs) {
            for (const [key, value] of Object.entries(attrs)) {
                if (value === null || value === undefined || value === false) continue;
                if (key === 'class') {
                    node.className = value;
                } else if (key === 'text') {
                    node.textContent = String(value);
                } else if (key === 'dataset') {
                    for (const [dk, dv] of Object.entries(value)) {
                        if (dv !== null && dv !== undefined) node.dataset[dk] = String(dv);
                    }
                } else if (key === 'disabled') {
                    node.disabled = Boolean(value);
                } else if (key.startsWith('on') && typeof value === 'function') {
                    node.addEventListener(key.slice(2).toLowerCase(), value);
                } else if (value === true) {
                    node.setAttribute(key, '');
                } else {
                    node.setAttribute(key, String(value));
                }
            }
        }
        appendChildren(node, children);
        return node;
    }

    function getFlashArea() {
        let area = document.getElementById('flashArea');
        if (!area) {
            area = h('div', { id: 'flashArea', class: 'flash-area' });
            document.body.prepend(area);
        }
        return area;
    }

    function showFlash(message, type) {
        const variant = type || 'danger';
        const area = getFlashArea();
        const alert = h(
            'div',
            { class: `alert alert-${variant} alert-dismissible fade show`, role: 'alert' },
            h('span', { text: message }),
            h(
                'button',
                {
                    type: 'button',
                    class: 'btn-close',
                    'aria-label': 'Закрыть',
                    onclick: () => alert.remove()
                }
            )
        );
        area.appendChild(alert);
        setTimeout(() => {
            if (alert.isConnected) alert.remove();
        }, 7000);
        return alert;
    }

    function showModifierNotification(data) {
        if (!data) return null;
        let area = document.getElementById('notificationArea');
        if (!area) {
            area = h('div', {
                id: 'notificationArea',
                class: 'notification-area',
                'aria-live': 'polite'
            });
            document.body.appendChild(area);
        }

        const participantName = data.participant_name || 'Игрок';
        const modifierName = data.modifier_name || data.text || '—';
        const description = data.description || '—';

        const bodyLines = [
            h(
                'p',
                { class: 'mb-1' },
                h('span', { class: 'modifier-notification-label' }, 'Кто: '),
                h('strong', null, participantName)
            )
        ];
        if (data.target_name) {
            bodyLines.push(
                h(
                    'p',
                    { class: 'mb-1' },
                    h('span', { class: 'modifier-notification-label' }, 'У кого: '),
                    h('strong', null, data.target_name)
                )
            );
        }
        if (data.trait_name) {
            bodyLines.push(
                h(
                    'p',
                    { class: 'mb-1' },
                    h('span', { class: 'modifier-notification-label' }, 'Характеристика: '),
                    data.trait_name
                )
            );
        }
        bodyLines.push(
            h(
                'p',
                { class: 'mb-1' },
                h('span', { class: 'modifier-notification-label' }, 'Модификатор: '),
                modifierName
            ),
            h(
                'p',
                { class: 'mb-0' },
                h('span', { class: 'modifier-notification-label' }, 'Описание: '),
                description
            )
        );

        const footer = h('div', { class: 'modifier-notification-footer' });
        const card = h(
            'div',
            { class: 'modifier-notification', role: 'alert' },
            h('div', { class: 'modifier-notification-title' }, 'Модификатор нажат'),
            h('div', { class: 'modifier-notification-body' }, ...bodyLines),
            footer
        );

        footer.appendChild(
            h(
                'button',
                {
                    type: 'button',
                    class: 'btn btn-sm btn-accent modifier-notification-btn',
                    onclick: () => card.remove()
                },
                'понял'
            )
        );
        area.appendChild(card);
        return card;
    }

    function createRoomSocket(roomCode) {
        if (typeof window.io !== 'function') {
            console.warn('Socket.IO client library is not available');
            return null;
        }
        const socket = window.io();
        window.bunkerSocket = socket;
        socket.on('connect', () => {
            socket.emit('subscribe_room', { room_code: roomCode });
        });
        return socket;
    }

    window.BunkerUI = {
        parseInitialState,
        h,
        showFlash,
        showModifierNotification,
        createRoomSocket
    };
})();
