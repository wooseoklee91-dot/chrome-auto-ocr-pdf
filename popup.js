const els = {
  statusDot: document.getElementById('statusDot'),
  statusLabel: document.getElementById('statusLabel'),
  statusText: document.getElementById('statusText'),
  pageCountPill: document.getElementById('pageCountPill'),
  sessionSelectWrap: document.getElementById('sessionSelectWrap'),
  sessionSelect: document.getElementById('sessionSelect'),
  toggleBtn: document.getElementById('toggleBtn'),
  resumeActions: document.getElementById('resumeActions'),
  resumeNextBtn: document.getElementById('resumeNextBtn'),
  resumeCurrentBtn: document.getElementById('resumeCurrentBtn'),
  openStudioBtn: document.getElementById('openStudioBtn'),
  clearBtn: document.getElementById('clearBtn'),

  keyMode: document.getElementById('keyMode'),
  colabUrl: document.getElementById('colabUrl'),
  captureFormat: document.getElementById('captureFormat'),
  maxPages: document.getElementById('maxPages'),
  stablePolls: document.getElementById('stablePolls'),
  noChangeTimeoutSec: document.getElementById('noChangeTimeoutSec'),
  autoFullscreen: document.getElementById('autoFullscreen'),
  autoStopNoChange: document.getElementById('autoStopNoChange'),
  autoOpenStudio: document.getElementById('autoOpenStudio'),
};

let currentState = { running: false, pageCount: 0, phase: 'idle', statusText: '대기 중', sessions: [] };
let selectedSessionId = null;

function sendMessage(msg) {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage(msg, (response) => {
      resolve(response);
    });
  });
}

const LEGACY_COLAB_URL = 'https://colab.research.google.com/';
const DEFAULT_COLAB_URL = 'https://colab.research.google.com/github/wooseoklee91-dot/chrome-auto-ocr-pdf/blob/main/colab_ocr_pdf.ipynb';

function readSettingsFromUI() {
  const rawColabUrl = (els.colabUrl.value || '').trim();
  return {
    keyMode: els.keyMode.value,
    colabUrl: !rawColabUrl || rawColabUrl === LEGACY_COLAB_URL ? DEFAULT_COLAB_URL : rawColabUrl,
    captureFormat: els.captureFormat.value,
    maxPages: Math.max(0, parseInt(els.maxPages.value, 10) || 0),
    stablePolls: Math.max(1, parseInt(els.stablePolls.value, 10) || 2),
    noChangeTimeoutMs: Math.max(2, parseInt(els.noChangeTimeoutSec.value, 10) || 5) * 1000,
    autoFullscreen: els.autoFullscreen.checked,
    autoStopNoChange: els.autoStopNoChange.checked,
    autoOpenStudio: els.autoOpenStudio.checked,
  };
}

function applySettingsToUI(s) {
  if (!s) return;
  els.keyMode.value = s.keyMode || 'cdp';
  els.colabUrl.value = !s.colabUrl || s.colabUrl === LEGACY_COLAB_URL ? DEFAULT_COLAB_URL : s.colabUrl;
  els.captureFormat.value = s.captureFormat || 'png';
  els.maxPages.value = s.maxPages != null ? s.maxPages : 0;
  els.stablePolls.value = s.stablePolls != null ? s.stablePolls : 2;
  els.noChangeTimeoutSec.value = Math.max(2, Math.round((s.noChangeTimeoutMs || 5000) / 1000));
  els.autoFullscreen.checked = s.autoFullscreen !== false;
  els.autoStopNoChange.checked = s.autoStopNoChange !== false;
  els.autoOpenStudio.checked = s.autoOpenStudio !== false;
}

function renderSessions(sessions, activeId) {
  if (!Array.isArray(sessions) || sessions.length === 0) {
    els.sessionSelectWrap.classList.add('hidden');
    selectedSessionId = null;
    return;
  }
  els.sessionSelectWrap.classList.remove('hidden');
  const prev = selectedSessionId;
  selectedSessionId =
    sessions.some((s) => s.id === prev) ? prev : (activeId && sessions.some((s) => s.id === activeId) ? activeId : sessions[0].id);

  els.sessionSelect.innerHTML = '';
  for (const s of sessions) {
    const opt = document.createElement('option');
    opt.value = s.id;
    const shortTitle = s.title.length > 26 ? `${s.title.slice(0, 26)}…` : s.title;
    opt.textContent = `${shortTitle} (${s.pageCount}장${s.doneCount > 0 ? `, OCR ${s.doneCount}` : ''})`;
    if (s.id === selectedSessionId) opt.selected = true;
    els.sessionSelect.appendChild(opt);
  }
}

function renderState(st) {
  if (!st) return;
  currentState = Object.assign({}, currentState, st);

  if (Array.isArray(st.sessions)) {
    renderSessions(st.sessions, st.sessionId);
  }

  const running = Boolean(currentState.running);
  const sessions = currentState.sessions || [];
  const selSession = sessions.find((s) => s.id === selectedSessionId) || null;
  const displayCount = running ? (currentState.pageCount || 0) : (selSession ? selSession.pageCount : (currentState.pageCount || 0));
  const hasSavedSessions = sessions.length > 0 && displayCount > 0;

  els.pageCountPill.textContent = `${displayCount}장`;
  els.statusText.textContent = currentState.statusText || (running ? '캡처 진행 중...' : '대기 중');

  els.statusDot.className = 'dot';
  els.resumeActions.classList.toggle('hidden', running || !hasSavedSessions);
  els.sessionSelect.disabled = running;

  if (running) {
    els.statusDot.classList.add('running');
    els.statusLabel.textContent = '캡처 실행 중';
    els.toggleBtn.textContent = '캡처 중지 및 PDF 스튜디오로';
    els.toggleBtn.classList.add('stop');
    els.clearBtn.disabled = true;
  } else if (currentState.phase === 'error') {
    els.statusDot.classList.add('error');
    els.statusLabel.textContent = '오류 / 중단됨';
    els.toggleBtn.textContent = hasSavedSessions ? '새 책 캡처 시작 (기존 유지)' : '자동 캡처 시작';
    els.toggleBtn.classList.remove('stop');
    els.clearBtn.disabled = !hasSavedSessions;
  } else if (currentState.phase === 'done') {
    els.statusDot.classList.add('done');
    els.statusLabel.textContent = '완료';
    els.toggleBtn.textContent = hasSavedSessions ? '새 책 캡처 시작 (기존 유지)' : '자동 캡처 시작';
    els.toggleBtn.classList.remove('stop');
    els.clearBtn.disabled = !hasSavedSessions;
  } else {
    els.statusLabel.textContent = hasSavedSessions ? `저장된 책 ${sessions.length}권` : '대기 중';
    els.toggleBtn.textContent = hasSavedSessions ? '새 책 캡처 시작 (기존 유지)' : '자동 캡처 시작';
    els.toggleBtn.classList.remove('stop');
    els.clearBtn.disabled = !hasSavedSessions;
  }
}

async function persistSettings() {
  await sendMessage({ type: 'SAVE_SETTINGS', settings: readSettingsFromUI() });
}

[
  els.keyMode,
  els.colabUrl,
  els.captureFormat,
  els.maxPages,
  els.stablePolls,
  els.noChangeTimeoutSec,
  els.autoFullscreen,
  els.autoStopNoChange,
  els.autoOpenStudio,
].forEach((el) => {
  el.addEventListener('change', persistSettings);
});

async function startWithMode(resumeMode, sessionId = null) {
  const settings = Object.assign(readSettingsFromUI(), {
    resumeMode,
    sessionId: sessionId || null,
  });
  await sendMessage({ type: 'SAVE_SETTINGS', settings: readSettingsFromUI() });
  const res = await sendMessage({ type: 'START_CAPTURE', settings });
  if (!res || !res.ok) {
    renderState({
      running: false,
      pageCount: currentState.pageCount,
      phase: 'error',
      statusText: (res && res.error) || '캡처를 시작할 수 없습니다.',
    });
  }
}

els.sessionSelect.addEventListener('change', () => {
  selectedSessionId = els.sessionSelect.value || null;
  renderState(currentState);
});

els.toggleBtn.addEventListener('click', async () => {
  if (currentState.running) {
    els.toggleBtn.disabled = true;
    await sendMessage({ type: 'STOP_CAPTURE' });
    setTimeout(() => { els.toggleBtn.disabled = false; }, 500);
    return;
  }
  // Always start a brand-new book session WITHOUT deleting existing books or interrupting OCR!
  await startWithMode('new', null);
});

els.resumeNextBtn.addEventListener('click', async () => {
  await startWithMode('next', selectedSessionId);
});

els.resumeCurrentBtn.addEventListener('click', async () => {
  await startWithMode('current', selectedSessionId);
});

els.openStudioBtn.addEventListener('click', async () => {
  await sendMessage({ type: 'OPEN_STUDIO', sessionId: selectedSessionId });
  window.close();
});

els.clearBtn.addEventListener('click', async () => {
  const sessions = currentState.sessions || [];
  const sel = sessions.find((s) => s.id === selectedSessionId);
  if (!sel) return;
  if (!confirm(`"${sel.title}" (${sel.pageCount}장) 세션만 삭제할까요?\n다른 책/OCR 작업에는 영향을 주지 않습니다.`)) return;
  const res = await sendMessage({ type: 'CLEAR_PAGES', sessionId: sel.id });
  if (res && res.ok) {
    const stateRes = await sendMessage({ type: 'GET_STATE' });
    if (stateRes && stateRes.state) renderState(stateRes.state);
  }
});

chrome.runtime.onMessage.addListener((message) => {
  if (message && message.type === 'STATE_UPDATE') {
    renderState(message.state);
  }
});

(async function init() {
  const [stateRes, settingsRes] = await Promise.all([
    sendMessage({ type: 'GET_STATE' }),
    sendMessage({ type: 'GET_SETTINGS' }),
  ]);
  if (settingsRes && settingsRes.settings) applySettingsToUI(settingsRes.settings);
  if (stateRes && stateRes.state) renderState(stateRes.state);
})();
