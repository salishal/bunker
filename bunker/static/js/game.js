(function () {
    'use strict';

    const initial = window.BunkerUI.parseInitialState();
    if (!initial) return;

    const h = window.BunkerUI.h;
    const code = initial.room.code;
    let state = initial;
    let redirecting = false;
    let busy = false;
    let tableBusy = false;
    const pendingReveals = new Set();
    const pendingModifiers = new Set();

    const els = {
        title: document.getElementById('gameTitle'),
        scenario: document.getElementById('scenarioText'),
        survivalDate: document.getElementById('survivalDate'),
        ownPanel: document.getElementById('ownPanel'),
        tableHead: document.querySelector('#gameTable thead'),
        tableBody: document.getElementById('gameTableBody'),
        modifiersBody: document.getElementById('modifiersBody'),
        stealModal: document.getElementById('stealTargetModal'),
        stealTitle: document.getElementById('stealTargetTitle'),
        stealHint: document.getElementById('stealTargetHint'),
        stealTargetList: document.getElementById('stealTargetList'),
        finishBtn: document.getElementById('finishBtn'),
        eliminatedNotice: document.getElementById('eliminatedNotice')
    };

    const stealModal = (els.stealModal && typeof bootstrap !== 'undefined' && bootstrap.Modal)
        ? bootstrap.Modal.getOrCreateInstance(els.stealModal)
        : null;

    function redirectTo(path) {
        if (redirecting) return;
        redirecting = true;
        window.location.href = path;
    }

    function handleStatus() {
        if (state.room.status === 'FINISHED') {
            redirectTo('/results/' + encodeURIComponent(code));
        } else if (state.room.status === 'WAITING') {
            redirectTo('/lobby/' + encodeURIComponent(code));
        }
    }

    function renderOwnPanel() {
        const me = state.me;
        const room = state.room;
        const selfParticipant = state.participants.find((p) => p.id === me.participant_id);
        const ownTraits = (selfParticipant && selfParticipant.traits) || {};

        const cards = state.traits_meta.map((meta) => {
            const trait = ownTraits[meta.key] || { revealed: false, value: null };
            const valueText = (trait.value !== null && trait.value !== undefined) ? String(trait.value) : '—';
            const children = [
                h('div', { class: 'trait-label' }, meta.label),
                h('div', { class: 'trait-value' }, valueText)
            ];

            if (trait.revealed) {
                children.push(h('span', { class: 'badge badge-revealed' }, 'Открыто'));
            } else if (me.status === 'ACTIVE' && room.status === 'PLAYING') {
                children.push(
                    h(
                        'button',
                        {
                            type: 'button',
                            class: 'btn btn-sm btn-outline-light reveal-btn',
                            dataset: { trait: meta.key },
                            disabled: pendingReveals.has(meta.key),
                            onclick: () => revealTrait(meta.key)
                        },
                        `Открыть ${meta.label.toLowerCase()}`
                    )
                );
            } else {
                children.push(h('span', { class: 'badge text-bg-secondary' }, 'Скрыто'));
            }
            return h('div', { class: 'trait-card' }, ...children);
        });

        els.ownPanel.replaceChildren(...cards);
    }

    function renderTraitEditorCell(p, meta, trait) {
        const options = (state.trait_options && state.trait_options[meta.key]) || [];
        const currentValue = (trait && trait.value !== null && trait.value !== undefined)
            ? String(trait.value)
            : null;

        const optionNodes = [
            h(
                'option',
                { value: '', disabled: true, selected: currentValue === null },
                currentValue === null ? '— скрыто —' : '— выберите —'
            )
        ];
        let currentFound = false;
        for (const optionValue of options) {
            const text = String(optionValue);
            const selected = currentValue !== null && text === currentValue;
            if (selected) currentFound = true;
            optionNodes.push(h('option', { value: text, selected }, text));
        }
        if (currentValue !== null && !currentFound) {
            optionNodes.push(
                h('option', { value: currentValue, disabled: true, selected: true }, currentValue + ' (текущее)')
            );
        }

        const children = [
            h(
                'select',
                {
                    class: 'form-select form-select-sm trait-edit-select',
                    dataset: { participantId: p.id, trait: meta.key },
                    'aria-label': `${meta.label}: ${p.name}`,
                    title: 'Изменить характеристику (доступно ведущему)',
                    disabled: tableBusy || busy,
                    onchange: (event) => editTrait(p.id, p.name, meta, event.target.value)
                },
                ...optionNodes
            )
        ];
        if (p.id === state.me.participant_id && trait && !trait.revealed) {
            children.push(h('span', { class: 'badge badge-own-hidden ms-1 mt-1' }, 'не открыто'));
        }
        return h('td', { class: 'trait-edit-cell' }, ...children);
    }

    function renderTable() {
        const me = state.me;
        const canEditTable = me.is_host && state.room.status === 'PLAYING';

        const headRow = h(
            'tr',
            null,
            h('th', { scope: 'col' }, 'Игрок'),
            ...state.traits_meta.map((meta) => h('th', { scope: 'col' }, meta.label))
        );
        els.tableHead.replaceChildren(headRow);

        const rows = state.participants.map((p) => {
            const isSelf = p.id === me.participant_id;
            const isEliminated = p.status === 'ELIMINATED';

            const nameParts = [p.name];
            if (isSelf) nameParts.push(h('span', { class: 'badge text-bg-light ms-1' }, 'Вы'));
            if (p.is_host) nameParts.push(h('span', { class: 'badge badge-host ms-1' }, 'Ведущий'));
            if (isEliminated) nameParts.push(h('span', { class: 'badge text-bg-danger ms-1' }, 'Исключён'));

            const playerCellChildren = [
                h('div', { class: 'player-name' }, ...nameParts)
            ];
            if (me.is_host && !isSelf && !p.is_host && p.status === 'ACTIVE') {
                playerCellChildren.push(
                    h(
                        'button',
                        {
                            type: 'button',
                            class: 'btn btn-sm btn-outline-danger mt-2 eliminate-btn',
                            dataset: { participantId: p.id },
                            disabled: busy || tableBusy,
                            onclick: () => eliminateParticipant(p.id, p.name)
                        },
                        'Исключить'
                    )
                );
            }

            const cells = [
                h('td', { class: 'player-cell' }, ...playerCellChildren)
            ];

            for (const meta of state.traits_meta) {
                const trait = p.traits ? p.traits[meta.key] : null;
                if (canEditTable) {
                    cells.push(renderTraitEditorCell(p, meta, trait));
                } else if (trait && trait.value !== null && trait.value !== undefined) {
                    const cellChildren = [
                        h('span', { class: 'trait-text' }, String(trait.value))
                    ];
                    if (isSelf && !trait.revealed) {
                        cellChildren.push(
                            h('span', { class: 'badge badge-own-hidden ms-1' }, 'не открыто')
                        );
                    }
                    cells.push(h('td', null, ...cellChildren));
                } else {
                    cells.push(
                        h(
                            'td',
                            null,
                            h(
                                'span',
                                {
                                    class: 'trait-locked',
                                    title: 'Характеристика ещё не открыта',
                                    'aria-label': 'Закрыто'
                                },
                                '🔒'
                            )
                        )
                    );
                }
            }

            return h(
                'tr',
                {
                    class: isEliminated ? 'eliminated-row' : null,
                    dataset: { participantId: p.id }
                },
                ...cells
            );
        });
        els.tableBody.replaceChildren(...rows);
    }

    function renderModifiers() {
        if (!els.modifiersBody) return;
        const me = state.me;
        const room = state.room;
        const selfParticipant = state.participants.find((p) => p.id === me.participant_id);
        const modifiers = (selfParticipant && selfParticipant.modifiers) || [];

        if (!modifiers.length) {
            els.modifiersBody.replaceChildren(
                h(
                    'tr',
                    null,
                    h('td', { colspan: 3, class: 'text-bunker-muted' }, 'Модификаторы не сгенерированы.')
                )
            );
            return;
        }

        const rows = modifiers.map((modifier) => {
            const canPress =
                me.status === 'ACTIVE' &&
                room.status === 'PLAYING' &&
                !modifier.used &&
                !pendingModifiers.has(modifier.id) &&
                !busy;

            const effectTitles = {
                steal_item: 'Нажмите, чтобы выбрать игрока и украсть предмет',
                random_health: 'Нажмите, чтобы выбрать игрока и сменить его здоровье на случайное',
                swap_health: 'Нажмите, чтобы выбрать игрока и поменяться с ним здоровьем',
                swap_trait: 'Нажмите, чтобы выбрать игрока и характеристику для обмена',
                heal_self: 'Нажмите, чтобы вылечиться'
            };
            let title = effectTitles[modifier.effect] || 'Нажмите, чтобы использовать модификатор';
            if (me.status !== 'ACTIVE') title = 'Исключённый игрок не может использовать модификаторы';
            else if (modifier.used) title = 'Модификатор уже использован';
            else if (room.status !== 'PLAYING') title = 'Модификаторы доступны только во время игры';

            return h(
                'tr',
                {
                    class: modifier.used ? 'modifier-used-row' : null,
                    dataset: { modifierId: modifier.id, effect: modifier.effect || '' }
                },
                h('td', null, h('span', { class: 'modifier-name' }, modifier.text)),
                h('td', { class: 'modifier-description' }, modifier.description || ''),
                h(
                    'td',
                    { class: 'text-end' },
                    h(
                        'button',
                        {
                            type: 'button',
                            class: 'modifier-btn' + (modifier.used ? ' modifier-used' : ''),
                            dataset: { modifierId: modifier.id, effect: modifier.effect || '' },
                            title,
                            disabled: !canPress,
                            onclick: () => handleModifierClick(modifier)
                        },
                        'выбрать'
                    )
                )
            );
        });

        els.modifiersBody.replaceChildren(...rows);
    }

    function render() {
        const room = state.room;
        const me = state.me;
        els.title.textContent = room.name;
        els.scenario.textContent = room.scenario || '';
        els.survivalDate.textContent = room.survival_date_display || '';
        if (els.eliminatedNotice) {
            els.eliminatedNotice.classList.toggle('d-none', me.status !== 'ELIMINATED');
        }
        if (els.finishBtn) {
            const showFinish = me.is_host && room.status === 'PLAYING';
            els.finishBtn.classList.toggle('d-none', !showFinish);
            els.finishBtn.disabled = busy || tableBusy;
        }
        renderOwnPanel();
        renderTable();
        renderModifiers();
    }

    function applyState(newState) {
        if (!newState || !newState.room || newState.room.code !== code) return;
        state = newState;
        render();
        handleStatus();
    }

    async function editTrait(participantId, participantName, meta, value) {
        if (tableBusy || busy) return;
        if (value === null || value === undefined || value === '') return;
        tableBusy = true;
        renderTable();
        renderModifiers();
        try {
            const data = await window.BunkerAPI(
                `/api/rooms/${encodeURIComponent(code)}/traits/edit`,
                {
                    method: 'POST',
                    body: {
                        participant_id: participantId,
                        trait: meta.key,
                        value: value
                    }
                }
            );
            if (data.state) applyState(data.state);
            if (data.changed) {
                window.BunkerUI.showFlash(
                    `Характеристика «${meta.label}» участника ${participantName} изменена.`,
                    'success'
                );
            }
        } catch (err) {
            window.BunkerUI.showFlash(err.message || 'Не удалось изменить характеристику.', 'danger');
        } finally {
            tableBusy = false;
            render();
        }
    }

    function handleModifierClick(modifier) {
        if (['steal_item', 'random_health', 'swap_health', 'swap_trait'].includes(modifier.effect)) {
            openTargetChooser(modifier.id, modifier.effect);
        } else {
            pressModifier(modifier.id);
        }
    }

    function hideChoiceModal() {
        if (stealModal) stealModal.hide();
    }

    function openChoiceModal(title, hint, options) {
        if (!els.stealTargetList || !stealModal) return;
        if (els.stealTitle) els.stealTitle.textContent = title;
        if (els.stealHint) els.stealHint.textContent = hint;
        if (!options.length) {
            els.stealTargetList.replaceChildren(
                h('div', { class: 'text-bunker-muted' }, 'Нет доступных вариантов.')
            );
        } else {
            const buttons = options.map((option) =>
                h(
                    'button',
                    {
                        type: 'button',
                        class: 'btn btn-outline-light text-start ' + (option.className || ''),
                        dataset: option.dataset || null,
                        disabled: Boolean(option.disabled),
                        onclick: option.onClick || null
                    },
                    option.label
                )
            );
            els.stealTargetList.replaceChildren(...buttons);
        }
        stealModal.show();
    }

    function openTargetChooser(modifierId, effect) {
        const configs = {
            steal_item: {
                title: 'Украсть предмет',
                hint: 'Выберите игрока, у которого хотите украсть предмет. Его инвентарь станет «пусто», а украденный предмет добавится к вашему инвентарю.',
                includeSelf: false,
                buttonClass: 'steal-target-btn'
            },
            random_health: {
                title: 'Здоровье на случайное',
                hint: 'Выберите игрока, чьё здоровье заменится на случайное значение из списка.',
                includeSelf: true,
                buttonClass: 'modifier-target-btn'
            },
            swap_health: {
                title: 'Смена здоровья',
                hint: 'Выберите игрока, с которым поменяетесь здоровьем.',
                includeSelf: false,
                buttonClass: 'modifier-target-btn'
            },
            swap_trait: {
                title: 'Поменяться характеристикой',
                hint: 'Выберите игрока, с которым хотите поменяться характеристикой.',
                includeSelf: false,
                buttonClass: 'modifier-target-btn'
            }
        };
        const config = configs[effect];
        if (!config) return;
        const me = state.me;
        const candidates = state.participants.filter(
            (p) =>
                p.status === 'ACTIVE' && (config.includeSelf || p.id !== me.participant_id)
        );
        const options = candidates.map((p) => {
            let label = p.name;
            if (p.id === me.participant_id) label += ' (вы)';
            else if (p.is_host) label += ' (ведущий)';
            return {
                label,
                className: config.buttonClass,
                dataset: { participantId: p.id },
                onClick: () => {
                    if (effect === 'swap_trait') {
                        openTraitChooser(modifierId, p);
                    } else {
                        hideChoiceModal();
                        pressModifier(modifierId, { target_participant_id: p.id });
                    }
                }
            };
        });
        openChoiceModal(config.title, config.hint, options);
    }

    function openTraitChooser(modifierId, target) {
        const options = state.traits_meta.map((meta) => ({
            label: meta.label,
            className: 'trait-choice-btn',
            dataset: { trait: meta.key },
            onClick: () => {
                hideChoiceModal();
                pressModifier(modifierId, {
                    target_participant_id: target.id,
                    trait: meta.key
                });
            }
        }));
        openChoiceModal(
            'Какую характеристику поменять?',
            `Выберите характеристику для обмена с игроком ${target.name}.`,
            options
        );
    }

    async function pressModifier(modifierId, params) {
        if (pendingModifiers.has(modifierId) || busy) return;
        pendingModifiers.add(modifierId);
        renderModifiers();
        const body = {};
        if (typeof params === 'number') {
            body.target_participant_id = params;
        } else if (params && typeof params === 'object') {
            Object.assign(body, params);
        }
        try {
            const data = await window.BunkerAPI(
                `/api/rooms/${encodeURIComponent(code)}/modifiers/${encodeURIComponent(modifierId)}/press`,
                { method: 'POST', body: body }
            );
            if (data.state) applyState(data.state);
        } catch (err) {
            window.BunkerUI.showFlash(err.message || 'Не удалось использовать модификатор.', 'danger');
        } finally {
            pendingModifiers.delete(modifierId);
            renderModifiers();
        }
    }

    async function revealTrait(traitKey) {
        if (pendingReveals.has(traitKey)) return;
        pendingReveals.add(traitKey);
        renderOwnPanel();
        try {
            const data = await window.BunkerAPI(
                `/api/rooms/${encodeURIComponent(code)}/reveal`,
                { method: 'POST', body: { trait: traitKey } }
            );
            if (data.state) applyState(data.state);
        } catch (err) {
            window.BunkerUI.showFlash(err.message || 'Не удалось открыть характеристику.', 'danger');
        } finally {
            pendingReveals.delete(traitKey);
            renderOwnPanel();
        }
    }

    async function eliminateParticipant(participantId, name) {
        if (busy) return;
        if (!window.confirm(`Исключить игрока «${name}» из игры?`)) return;
        busy = true;
        renderTable();
        try {
            const data = await window.BunkerAPI(
                `/api/rooms/${encodeURIComponent(code)}/eliminate`,
                { method: 'POST', body: { participant_id: participantId } }
            );
            if (data.state) applyState(data.state);
        } catch (err) {
            window.BunkerUI.showFlash(err.message || 'Не удалось исключить игрока.', 'danger');
        } finally {
            busy = false;
            render();
        }
    }

    async function finishGame() {
        if (busy) return;
        if (!window.confirm('Завершить игру и перейти к финальному опроснику?')) return;
        busy = true;
        render();
        try {
            const data = await window.BunkerAPI(
                `/api/rooms/${encodeURIComponent(code)}/finish`,
                { method: 'POST' }
            );
            if (data.redirect) {
                redirectTo(data.redirect);
            } else if (data.state) {
                applyState(data.state);
            }
        } catch (err) {
            window.BunkerUI.showFlash(err.message || 'Не удалось завершить игру.', 'danger');
            busy = false;
            render();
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

    if (els.finishBtn) els.finishBtn.addEventListener('click', finishGame);

    render();

    const socket = window.BunkerUI.createRoomSocket(code);
    if (socket) {
        socket.on('room_state', (s) => applyState(s));
        socket.on('game_finished', (payload) => {
            if (payload && payload.room_code === code) {
                redirectTo('/results/' + encodeURIComponent(code));
            }
        });
        socket.on('modifier_pressed', (payload) => {
            if (payload && payload.room_code === code) {
                window.BunkerUI.showModifierNotification(payload);
            }
        });
        socket.on('error', (payload) => {
            window.BunkerUI.showFlash((payload && payload.message) || 'Ошибка.', 'danger');
        });
    } else {
        setInterval(refreshState, 4000);
    }
})();
