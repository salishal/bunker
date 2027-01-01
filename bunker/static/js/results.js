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
        title: document.getElementById('resultsTitle'),
        date: document.getElementById('resultsDate'),
        remaining: document.getElementById('resultsRemaining'),
        hint: document.getElementById('questionnaireHint'),
        questionsList: document.getElementById('questionsList'),
        calcPanel: document.getElementById('calcPanel'),
        calcBtn: document.getElementById('calcBtn'),
        progress: document.getElementById('answersProgress'),
        resultBlock: document.getElementById('resultBlock')
    };

    function redirectTo(path) {
        if (redirecting) return;
        redirecting = true;
        window.location.href = path;
    }

    function handleStatus() {
        if (state.room.status === 'WAITING') {
            redirectTo('/lobby/' + encodeURIComponent(code));
        } else if (state.room.status === 'PLAYING') {
            redirectTo('/game/' + encodeURIComponent(code));
        }
    }

    function renderQuestions(quiz) {
        const cards = quiz.questions.map((q, idx) => {
            const buttons = [
                h(
                    'button',
                    {
                        type: 'button',
                        class: 'btn answer-btn ' + (q.answer === 'yes' ? 'btn-success' : 'btn-outline-success'),
                        dataset: { answer: 'yes' },
                        disabled: !quiz.can_edit || busy,
                        onclick: () => setAnswer(q.index, 'yes')
                    },
                    'ДА'
                ),
                h(
                    'button',
                    {
                        type: 'button',
                        class: 'btn answer-btn ' + (q.answer === 'no' ? 'btn-danger' : 'btn-outline-danger'),
                        dataset: { answer: 'no' },
                        disabled: !quiz.can_edit || busy,
                        onclick: () => setAnswer(q.index, 'no')
                    },
                    'НЕТ'
                )
            ];
            let answerText = 'Нет ответа';
            if (q.answer === 'yes') answerText = 'Ответ: ДА';
            else if (q.answer === 'no') answerText = 'Ответ: НЕТ';

            return h(
                'div',
                { class: 'question-card mb-3', dataset: { questionIndex: q.index } },
                h('div', { class: 'question-number' }, `Вопрос №${idx + 1}`),
                h('p', { class: 'question-text' }, q.text),
                h(
                    'div',
                    { class: 'd-flex flex-wrap gap-2 align-items-center' },
                    ...buttons,
                    h('span', { class: 'small text-bunker-muted' }, answerText)
                )
            );
        });
        els.questionsList.replaceChildren(...cards);
    }

    function renderResult(quiz) {
        if (!quiz.result) {
            els.resultBlock.replaceChildren();
            return;
        }
        const result = quiz.result;
        const stats = [
            ['Положительных ответов', result.positive],
            ['Отрицательных ответов', result.negative],
            ['Порог', `${result.threshold} из ${result.max_score}`],
            ['Установленная дата', state.room.survival_date_display],
            ['Осталось участников', state.room.remaining_count]
        ].map(([label, value]) =>
            h('li', null, `${label}: `, h('strong', null, String(value)))
        );

        const card = h(
            'div',
            { class: 'result-card ' + (result.success ? 'result-success' : 'result-failure') },
            h('div', { class: 'result-label' }, result.success ? 'УСПЕХ' : 'ПРОВАЛ'),
            h('p', { class: 'result-message' }, result.message),
            h('ul', { class: 'result-stats mb-0' }, ...stats)
        );
        els.resultBlock.replaceChildren(card);
    }

    function render() {
        const room = state.room;
        els.title.textContent = room.name;
        els.date.textContent = room.survival_date_display || '';
        els.remaining.textContent = String(room.remaining_count);

        const quiz = state.questionnaire;
        if (!quiz) return;

        if (quiz.result) {
            els.hint.textContent = 'Результат рассчитан. Ответы зафиксированы.';
        } else if (quiz.is_host) {
            els.hint.textContent =
                'Ответьте на все вопросы, затем нажмите «Рассчитать результат». До расчёта ответы можно менять.';
        } else {
            els.hint.textContent =
                'Ведущий заполняет опросник. Ответы и итог появятся здесь автоматически.';
        }

        renderQuestions(quiz);
        renderResult(quiz);

        if (els.calcPanel) {
            const showCalc = quiz.is_host && !quiz.result;
            els.calcPanel.classList.toggle('d-none', !showCalc);
            if (els.calcBtn) els.calcBtn.disabled = busy || !quiz.all_answered;
            if (els.progress) {
                els.progress.textContent = `${quiz.answers_count} из ${quiz.total}`;
            }
        }
    }

    function applyState(newState) {
        if (!newState || !newState.room || newState.room.code !== code) return;
        state = newState;
        render();
        handleStatus();
    }

    async function setAnswer(questionIndex, answer) {
        if (busy) return;
        busy = true;
        render();
        try {
            const data = await window.BunkerAPI(
                `/api/rooms/${encodeURIComponent(code)}/answers`,
                { method: 'POST', body: { question_index: questionIndex, answer } }
            );
            if (data.state) applyState(data.state);
        } catch (err) {
            window.BunkerUI.showFlash(err.message || 'Не удалось сохранить ответ.', 'danger');
            if (err.code === 'already_calculated') {
                await refreshState();
            }
        } finally {
            busy = false;
            render();
        }
    }

    async function calculateResult() {
        if (busy) return;
        busy = true;
        render();
        try {
            const data = await window.BunkerAPI(
                `/api/rooms/${encodeURIComponent(code)}/calculate`,
                { method: 'POST' }
            );
            if (data.state) applyState(data.state);
        } catch (err) {
            window.BunkerUI.showFlash(err.message || 'Не удалось рассчитать результат.', 'danger');
        } finally {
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

    if (els.calcBtn) els.calcBtn.addEventListener('click', calculateResult);

    render();

    const socket = window.BunkerUI.createRoomSocket(code);
    if (socket) {
        socket.on('room_state', (s) => applyState(s));
        socket.on('error', (payload) => {
            window.BunkerUI.showFlash((payload && payload.message) || 'Ошибка.', 'danger');
        });
    } else {
        setInterval(refreshState, 4000);
    }
})();
