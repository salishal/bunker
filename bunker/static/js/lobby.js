(function () {
    'use strict';

    const initial = window.BunkerUI.parseInitialState();
    if (!initial) return;

    const h = window.BunkerUI.h;
    const code = initial.room.code;
    let state = initial;
    let redirecting = false;
    let busy = false;

    const els = {
        title: document.getElementById('lobbyTitle'),
        roomCode: document.getElementById('roomCode'),
        participantsCount: document.getElementById('participantsCount'),
        playersBody: document.getElementById('lobbyPlayersBody'),
        startBtn: document.getElementById('startGameBtn'),
        startHint: document.getElementById('startHint'),
        leaveBtn: document.getElementById('leaveBtn'),
        copyBtn: document.getElementById('copyInviteBtn'),
        inviteLink: document.getElementById('inviteLink')
    };

    function redirectTo(path) {
        if (redirecting) return;
        redirecting = true;
        window.location.href = path;
    }

    function handleStatus() {
        if (state.room.status === 'PLAYING') {
            redirectTo('/game/' + encodeURIComponent(code));
        } else if (state.room.status === 'FINISHED') {
            redirectTo('/results/' + encodeURIComponent(code));
        }
    }

    function render() {
        const room = state.room;
        const me = state.me;
        els.title.textContent = room.name;
        els.roomCode.textContent = room.code;
        els.participantsCount.textContent = String(room.participants_count);

        const rows = state.participants.map((p, index) => {
            const nameCell = [p.name];
            if (p.id === me.participant_id) {
                nameCell.push(h('span', { class: 'badge text-bg-light ms-1' }, 'Вы'));
            }
            const roleCell = p.is_host
                ? h('span', { class: 'badge badge-host' }, 'Ведущий')
                : h('span', { class: 'badge text-bg-secondary' }, 'Игрок');
            return h(
                'tr',
                null,
                h('td', null, String(index + 1)),
                h('td', null, nameCell),
                h('td', null, roleCell)
            );
        });
        els.playersBody.replaceChildren(...rows);

        const minPlayers = state.config.min_players_to_start;
        const count = room.participants_count;
        if (els.startBtn) {
            els.startBtn.classList.toggle('d-none', !me.is_host);
            els.startBtn.disabled = busy || count < minPlayers;
        }
        if (els.startHint) {
            if (count < minPlayers) {
                els.startHint.textContent =
                    `Для начала игры нужно минимум ${minPlayers} участника(ов). Сейчас в комнате: ${count}.`;
            } else if (me.is_host) {
                els.startHint.textContent = 'Участников достаточно. Можно начинать игру.';
            } else {
                els.startHint.textContent = 'Все готово. Ожидание, пока ведущий начнёт игру.';
            }
        }
    }

    function applyState(newState) {
        if (!newState || !newState.room || newState.room.code !== code) return;
        state = newState;
        render();
        handleStatus();
    }

    async function startGame() {
        if (busy) return;
        busy = true;
        render();
        try {
            const data = await window.BunkerAPI(
                `/api/rooms/${encodeURIComponent(code)}/start`,
                { method: 'POST' }
            );
            if (data.state) applyState(data.state);
            redirectTo(data.redirect || ('/game/' + encodeURIComponent(code)));
        } catch (err) {
            window.BunkerUI.showFlash(err.message || 'Не удалось начать игру.', 'danger');
        } finally {
            busy = false;
            render();
        }
    }

    async function leaveRoom() {
        if (busy) return;
        const message = state.me.is_host
            ? 'Закрыть комнату? Все приглашённые участники потеряют доступ к лобби.'
            : 'Покинуть комнату ожидания?';
        if (!window.confirm(message)) return;
        busy = true;
        try {
            const data = await window.BunkerAPI(
                `/api/rooms/${encodeURIComponent(code)}/leave`,
                { method: 'POST' }
            );
            redirectTo(data.redirect || '/');
        } catch (err) {
            window.BunkerUI.showFlash(err.message || 'Не удалось покинуть комнату.', 'danger');
            busy = false;
        }
    }

    async function copyInvite() {
        const value = els.inviteLink.value;
        let copied = false;
        try {
            if (navigator.clipboard && window.isSecureContext) {
                await navigator.clipboard.writeText(value);
                copied = true;
            }
        } catch (err) {
            copied = false;
        }
        if (!copied) {
            els.inviteLink.focus();
            els.inviteLink.select();
            els.inviteLink.setSelectionRange(0, value.length);
            try { copied = document.execCommand('copy'); } catch (err) { copied = false; }
        }
        if (els.copyBtn) {
            const original = 'Скопировать ссылку';
            els.copyBtn.textContent = copied ? 'Ссылка скопирована' : 'Скопируйте вручную';
            setTimeout(() => { els.copyBtn.textContent = original; }, 2000);
        }
    }

    async function refreshState() {
        try {
            const fresh = await window.BunkerAPI(`/api/rooms/${encodeURIComponent(code)}/state`);
            applyState(fresh);
        } catch (err) {
            // Тихо игнорируем временные сетевые ошибки фонового обновления.
        }
    }

    if (els.startBtn) els.startBtn.addEventListener('click', startGame);
    if (els.leaveBtn) els.leaveBtn.addEventListener('click', leaveRoom);
    if (els.copyBtn) els.copyBtn.addEventListener('click', copyInvite);

    render();

    const socket = window.BunkerUI.createRoomSocket(code);
    if (socket) {
        socket.on('room_state', (s) => applyState(s));
        socket.on('game_started', (payload) => {
            if (payload && payload.room_code === code) {
                redirectTo('/game/' + encodeURIComponent(code));
            }
        });
        socket.on('room_closed', (payload) => {
            if (payload && payload.room_code === code) redirectTo('/');
        });
        socket.on('error', (payload) => {
            window.BunkerUI.showFlash((payload && payload.message) || 'Ошибка.', 'danger');
        });
    } else {
        setInterval(refreshState, 4000);
    }
})();
