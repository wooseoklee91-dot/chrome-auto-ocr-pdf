importScripts('db.js');

const DEFAULT_SETTINGS = {
  keyMode: 'cdp',            // 'cdp' (trusted hardware key) | 'js' (synthetic event)
  captureFormat: 'png',      // 'png' | 'jpeg'
  jpegQuality: 92,
  minDelayMs: 250,           // wait immediately after pressing ArrowRight
  pollIntervalMs: 600,       // >= 550ms to stay under Chrome's 2/sec captureVisibleTab quota
  changeThreshold: 0.45,     // % mean grayscale diff to detect page turn
  settleThreshold: 0.15,     // % mean grayscale diff to consider rendering settled
  stablePolls: 2,            // consecutive stable frames after change
  noChangeTimeoutMs: 5000,   // stop if screen stays identical for this long after key press
  maxWaitMs: 12000,          // max wait for rendering to settle per page
  autoStopNoChange: true,    // auto-stop when last page reached
  maxPages: 0,               // 0 = infinite
  autoOpenStudio: true,      // open Studio tab on stop
  autoFullscreen: true,      // enter F11 fullscreen when capture starts & restore on stop
  colabUrl: 'https://colab.research.google.com/github/wooseoklee91-dot/chrome-auto-ocr-pdf/blob/main/colab_ocr_pdf.ipynb', // GitHub-synced Colab notebook URL
  clearBeforeStart: false,   // kept for compatibility (new capture always isolates session)
};

const SIG_WIDTH = 128;
const SIG_HEIGHT = 72;
const MIN_CAPTURE_GAP_MS = 540;

const state = {
  running: false,
  stopRequested: false,
  tabId: null,
  windowId: null,
  sessionId: null,
  sessionTitle: null,
  pageCount: 0,
  statusText: '대기 중',
  phase: 'idle', // 'idle' | 'capturing' | 'turning' | 'waiting_render' | 'stopping' | 'done' | 'error'
  lastError: null,
  lastDiff: 0,
  startedAt: null,
  debuggerAttached: false,
  lastCaptureAt: 0,
};

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

const LEGACY_COLAB_URL = 'https://colab.research.google.com/';
const GITHUB_COLAB_URL = 'https://colab.research.google.com/github/wooseoklee91-dot/chrome-auto-ocr-pdf/blob/main/colab_ocr_pdf.ipynb';

async function getSettings() {
  const stored = await chrome.storage.local.get('settings');
  const merged = Object.assign({}, DEFAULT_SETTINGS, stored.settings || {});
  if (!merged.colabUrl || merged.colabUrl === LEGACY_COLAB_URL) {
    merged.colabUrl = GITHUB_COLAB_URL;
  }
  return merged;
}

async function saveSettings(patch) {
  const current = await getSettings();
  const next = Object.assign({}, current, patch);
  await chrome.storage.local.set({ settings: next });
  return next;
}

function setBadge(text, color = '#2563eb') {
  chrome.action.setBadgeText({ text: String(text || '') });
  if (color) {
    chrome.action.setBadgeBackgroundColor({ color });
  }
}

function broadcastState() {
  const payload = {
    type: 'STATE_UPDATE',
    state: {
      running: state.running,
      tabId: state.tabId,
      sessionId: state.sessionId,
      sessionTitle: state.sessionTitle,
      pageCount: state.pageCount,
      statusText: state.statusText,
      phase: state.phase,
      lastError: state.lastError,
      lastDiff: state.lastDiff,
      startedAt: state.startedAt,
    },
  };
  chrome.runtime.sendMessage(payload).catch(() => {
    // No popup/studio listener open — ignore
  });
}

function updateStatus(phase, statusText, extra = {}) {
  state.phase = phase;
  state.statusText = statusText;
  Object.assign(state, extra);
  broadcastState();
}

async function attachDebugger(tabId) {
  if (state.debuggerAttached) return;
  await chrome.debugger.attach({ tabId }, '1.3');
  state.debuggerAttached = true;
}

async function detachDebugger(tabId) {
  if (!state.debuggerAttached || tabId == null) return;
  try {
    await chrome.debugger.detach({ tabId });
  } catch (_) {
    // Ignore if already detached / tab closed
  }
  state.debuggerAttached = false;
}

chrome.debugger.onDetach.addListener((source, reason) => {
  if (source.tabId === state.tabId) {
    state.debuggerAttached = false;
    if (state.running && reason === 'canceled_by_user') {
      state.stopRequested = true;
      updateStatus('stopping', '디버거 연결이 해제되어 중지합니다...');
    }
  }
});

chrome.tabs.onRemoved.addListener((tabId) => {
  if (tabId === state.tabId && state.running) {
    state.stopRequested = true;
    state.debuggerAttached = false;
    updateStatus('stopping', '대상 탭이 닫혀 중지합니다...');
  }
});

async function pressRightArrowCDP(tabId) {
  const keyBase = {
    key: 'ArrowRight',
    code: 'ArrowRight',
    windowsVirtualKeyCode: 39,
    nativeVirtualKeyCode: 39,
    location: 0,
  };
  await chrome.debugger.sendCommand(
    { tabId },
    'Input.dispatchKeyEvent',
    Object.assign({ type: 'rawKeyDown' }, keyBase)
  );
  await sleep(35);
  await chrome.debugger.sendCommand(
    { tabId },
    'Input.dispatchKeyEvent',
    Object.assign({ type: 'keyUp' }, keyBase)
  );
}

async function pressRightArrowJS(tabId) {
  await chrome.scripting.executeScript({
    target: { tabId },
    func: () => {
      const target = document.activeElement || document.body || document;
      const opts = {
        key: 'ArrowRight',
        code: 'ArrowRight',
        keyCode: 39,
        which: 39,
        bubbles: true,
        cancelable: true,
        composed: true,
      };
      target.dispatchEvent(new KeyboardEvent('keydown', opts));
      target.dispatchEvent(new KeyboardEvent('keyup', opts));
      window.dispatchEvent(new KeyboardEvent('keydown', opts));
      window.dispatchEvent(new KeyboardEvent('keyup', opts));
    },
  });
}

async function pressRightArrow(tabId, keyMode) {
  if (keyMode === 'cdp') {
    await pressRightArrowCDP(tabId);
  } else {
    await pressRightArrowJS(tabId);
  }
}

async function probeDomReady(tabId) {
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId },
      func: () => {
        const imgs = Array.from(document.querySelectorAll('img'));
        let pendingImages = 0;
        for (const img of imgs) {
          const rect = img.getBoundingClientRect();
          const inView =
            rect.width > 0 &&
            rect.height > 0 &&
            rect.bottom > 0 &&
            rect.right > 0 &&
            rect.top < window.innerHeight &&
            rect.left < window.innerWidth;
          if (inView && !img.complete) {
            pendingImages++;
          }
        }
        return {
          readyState: document.readyState,
          pendingImages,
        };
      },
    });
    const res = results && results[0] && results[0].result;
    if (!res) return true;
    return res.readyState === 'complete' && res.pendingImages === 0;
  } catch (_) {
    // Restricted page / cross-origin frame — fall back to pixel stability only
    return true;
  }
}

async function captureFrame(windowId, settings) {
  const now = Date.now();
  const gap = now - state.lastCaptureAt;
  if (gap < MIN_CAPTURE_GAP_MS) {
    await sleep(MIN_CAPTURE_GAP_MS - gap);
  }

  const options =
    settings.captureFormat === 'jpeg'
      ? { format: 'jpeg', quality: Math.max(50, Math.min(100, Number(settings.jpegQuality) || 92)) }
      : { format: 'png' };

  let lastErr = null;
  for (let attempt = 0; attempt < 4; attempt++) {
    try {
      const dataUrl = await chrome.tabs.captureVisibleTab(windowId, options);
      state.lastCaptureAt = Date.now();
      return dataUrl;
    } catch (err) {
      lastErr = err;
      const msg = String(err && err.message ? err.message : err);
      if (msg.includes('MAX_CAPTURE_VISIBLE_TAB_CALLS_PER_SECOND') || msg.includes('quota')) {
        await sleep(450 + attempt * 200);
        continue;
      }
      throw err;
    }
  }
  throw lastErr;
}

async function dataUrlToBlob(dataUrl) {
  const res = await fetch(dataUrl);
  return await res.blob();
}

async function computeSignature(blob) {
  const bitmap = await createImageBitmap(blob);
  const width = bitmap.width;
  const height = bitmap.height;

  const canvas = new OffscreenCanvas(SIG_WIDTH, SIG_HEIGHT);
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  ctx.drawImage(bitmap, 0, 0, SIG_WIDTH, SIG_HEIGHT);
  bitmap.close();

  const imgData = ctx.getImageData(0, 0, SIG_WIDTH, SIG_HEIGHT).data;
  const gray = new Uint8Array(SIG_WIDTH * SIG_HEIGHT);
  for (let i = 0, j = 0; i < imgData.length; i += 4, j++) {
    gray[j] = (imgData[i] * 0.299 + imgData[i + 1] * 0.587 + imgData[i + 2] * 0.114) | 0;
  }
  return { gray, width, height };
}

function diffPercent(sigA, sigB) {
  if (!sigA || !sigB || sigA.gray.length !== sigB.gray.length) return 100;
  let sum = 0;
  const a = sigA.gray;
  const b = sigB.gray;
  for (let i = 0; i < a.length; i++) {
    sum += Math.abs(a[i] - b[i]);
  }
  // Mean absolute difference mapped to 0..100%
  return (sum / (a.length * 255)) * 100;
}

async function openOrFocusStudio(sessionId = null) {
  const baseUrl = chrome.runtime.getURL('studio.html');
  const query = new URLSearchParams();
  if (sessionId) query.set('session', sessionId);
  const targetUrl = query.toString() ? `${baseUrl}?${query.toString()}` : baseUrl;

  const tabs = await chrome.tabs.query({ url: `${baseUrl}*` });
  if (tabs && tabs.length > 0 && sessionId) {
    const match = tabs.find((t) => t.url && t.url.includes(`session=${encodeURIComponent(sessionId)}`));
    if (match) {
      await chrome.tabs.update(match.id, { active: true });
      if (match.windowId != null) {
        await chrome.windows.update(match.windowId, { focused: true });
      }
      return match.id;
    }
  } else if (tabs && tabs.length > 0 && !sessionId) {
    const existing = tabs[0];
    await chrome.tabs.update(existing.id, { active: true });
    if (existing.windowId != null) {
      await chrome.windows.update(existing.windowId, { focused: true });
    }
    return existing.id;
  }

  const created = await chrome.tabs.create({ url: targetUrl, active: true });
  return created.id;
}

async function runCaptureLoop(tab, settings) {
  state.running = true;
  state.stopRequested = false;
  state.tabId = tab.id;
  state.windowId = tab.windowId;
  state.lastError = null;
  state.startedAt = Date.now();
  state.lastDiff = 0;

  const resumeMode = settings.resumeMode || 'auto'; // 'new' | 'current' | 'next' | 'auto'
  let prevWindowState = null;
  let enteredFullscreen = false;

  try {
    if (settings.autoFullscreen && tab.windowId != null) {
      try {
        const win = await chrome.windows.get(tab.windowId);
        if (win && win.state && win.state !== 'fullscreen') {
          prevWindowState = win.state;
          updateStatus('capturing', '전체화면(F11) 전환 중...');
          await chrome.windows.update(tab.windowId, { state: 'fullscreen' });
          enteredFullscreen = true;
          await sleep(650); // wait for fullscreen animation and layout reflow
        }
      } catch (_) {
        // Ignore if window state cannot be updated
      }
    }

    const rawTitle = (tab.title || 'capture_ocr').replace(/[\\/:*?"<>|]+/g, '_').trim() || 'capture_ocr';
    let session = null;

    if (resumeMode === 'new') {
      // NEVER delete existing books! Always create a fresh isolated session.
      session = await AutoOCRDB.createSession(rawTitle, {
        lastTabId: tab.id,
        lastWindowId: tab.windowId,
      });
    } else if (settings.sessionId) {
      session = await AutoOCRDB.ensureSession(settings.sessionId, rawTitle);
      await AutoOCRDB.updateSession(session.id, {
        lastTabId: tab.id,
        lastWindowId: tab.windowId,
      });
    } else {
      const sessions = await AutoOCRDB.listSessions();
      if (sessions.length > 0 && (resumeMode === 'current' || resumeMode === 'next')) {
        session = sessions[0];
        await AutoOCRDB.updateSession(session.id, {
          lastTabId: tab.id,
          lastWindowId: tab.windowId,
        });
      } else {
        session = await AutoOCRDB.createSession(rawTitle, {
          lastTabId: tab.id,
          lastWindowId: tab.windowId,
        });
      }
    }

    const sessionId = session.id;
    state.sessionId = sessionId;
    state.sessionTitle = session.title;
    await AutoOCRDB.setMeta('activeSessionId', sessionId);
    await AutoOCRDB.setMeta('defaultTitle', session.title);

    const existingPages = await AutoOCRDB.getAllPages(sessionId);
    state.pageCount = existingPages.length;
    const isResuming = existingPages.length > 0 && resumeMode !== 'new';
    const lastSavedPage = existingPages.length > 0 ? existingPages[existingPages.length - 1] : null;
    let lastSavedSig = null;
    if (isResuming && lastSavedPage && lastSavedPage.imageBlob) {
      try {
        lastSavedSig = await computeSignature(lastSavedPage.imageBlob);
      } catch (_) {
        lastSavedSig = null;
      }
    }

    // Keep last captured tabId so Studio can resume on it directly
    await chrome.storage.local.set({
      lastSession: {
        sessionId,
        tabId: tab.id,
        windowId: tab.windowId,
        title: session.title,
        updatedAt: Date.now(),
      },
    });

    if (settings.keyMode === 'cdp') {
      updateStatus('capturing', '디버거(실제 키 입력) 연결 중...');
      await attachDebugger(tab.id);
    }

    setBadge('RUN', '#dc2626');

    let prevBlob = null;
    let prevSig = null;
    let capturedThisRun = 0;

    if (resumeMode === 'next' && isResuming && lastSavedSig) {
      // Resume from the NEXT page: use the last saved signature as prevSig,
      // and jump straight into the loop so the first action is pressing ArrowRight.
      prevSig = lastSavedSig;
      prevBlob = lastSavedPage.imageBlob;
      setBadge(String(state.pageCount), '#dc2626');
      updateStatus('turning', `${state.pageCount}페이지 이후부터 재개합니다 (다음 페이지로 이동 중)...`);
    } else {
      // Step 1: Capture initial visible screen (skip if resuming & identical to last saved page)
      updateStatus(
        'capturing',
        isResuming ? `현재 화면 확인 중 (기존 ${state.pageCount}장 유지)...` : `[${session.title}] 1번째 화면 캡처 중...`
      );
      const firstUrl = await captureFrame(tab.windowId, settings);
      const firstBlob = await dataUrlToBlob(firstUrl);
      const firstSig = await computeSignature(firstBlob);

      const isDupOfLast =
        isResuming && lastSavedSig && diffPercent(firstSig, lastSavedSig) < settings.changeThreshold;

      if (isDupOfLast) {
        prevBlob = lastSavedPage.imageBlob;
        prevSig = lastSavedSig;
        setBadge(String(state.pageCount), '#dc2626');
        updateStatus('turning', `마지막 저장 페이지(#${state.pageCount})와 동일 → 중복 건너뛰고 다음 페이지로 이동`);
      } else {
        prevBlob = firstBlob;
        prevSig = firstSig;
        state.pageCount += 1;
        capturedThisRun += 1;
        await AutoOCRDB.savePage({
          sessionId,
          pageNumber: state.pageCount,
          imageBlob: prevBlob,
          width: prevSig.width,
          height: prevSig.height,
          timestamp: Date.now(),
          status: 'pending',
        });

        setBadge(String(state.pageCount), '#dc2626');
        updateStatus('capturing', `${state.pageCount}페이지 저장 완료`);
      }
    }

    // Step 2: Infinite loop (press Right Arrow -> wait render -> capture)
    while (!state.stopRequested) {
      if (settings.maxPages > 0 && capturedThisRun >= settings.maxPages) {
        updateStatus('done', `설정된 최대 페이지(${settings.maxPages}장) 캡처 완료!`);
        break;
      }

      // Press Right Arrow
      updateStatus('turning', `${state.pageCount}페이지 완료 → 오른쪽 화살표 입력...`);
      await pressRightArrow(tab.id, settings.keyMode);

      if (settings.minDelayMs > 0) {
        await sleep(settings.minDelayMs);
      }
      if (state.stopRequested) break;

      // Poll until screen changes and stabilizes
      const turnStart = Date.now();
      let changed = false;
      let stableStreak = 0;
      let lastPollSig = prevSig;
      let latestBlob = null;
      let latestSig = null;

      updateStatus('waiting_render', '화면 전환 및 렌더링 대기 중...');

      while (!state.stopRequested) {
        const pollGap = Math.max(MIN_CAPTURE_GAP_MS, Number(settings.pollIntervalMs) || 600);
        const elapsed = Date.now() - turnStart;

        const pollUrl = await captureFrame(tab.windowId, settings);
        latestBlob = await dataUrlToBlob(pollUrl);
        latestSig = await computeSignature(latestBlob);

        const diffFromPrev = diffPercent(latestSig, prevSig);
        const diffFromLast = diffPercent(latestSig, lastPollSig);
        state.lastDiff = Number(diffFromPrev.toFixed(2));

        if (!changed && diffFromPrev >= settings.changeThreshold) {
          changed = true;
          stableStreak = 0;
          updateStatus('waiting_render', `화면 전환 감지 (변화 ${state.lastDiff}%) → 렌더링 안정화 대기...`);
        } else if (changed) {
          if (diffFromLast <= settings.settleThreshold) {
            const domReady = await probeDomReady(tab.id);
            if (domReady) {
              stableStreak += 1;
              updateStatus(
                'waiting_render',
                `렌더링 안정화 확인 중 (${stableStreak}/${settings.stablePolls})...`
              );
              if (stableStreak >= settings.stablePolls) {
                break;
              }
            } else {
              updateStatus('waiting_render', '이미지/리소스 로딩 대기 중...');
              stableStreak = 0;
            }
          } else {
            stableStreak = 0;
            updateStatus('waiting_render', `화면 갱신 중 (변화 ${diffFromLast.toFixed(2)}%)...`);
          }
        } else {
          // Not changed yet
          const elapsedNow = Date.now() - turnStart;
          if (settings.autoStopNoChange && elapsedNow >= settings.noChangeTimeoutMs) {
            state.stopRequested = true;
            updateStatus(
              'done',
              `화면 변화 없음(${Math.round(elapsedNow / 1000)}초) → 마지막 페이지로 판단하여 자동 종료 (총 ${state.pageCount}장)`
            );
            break;
          }
        }

        lastPollSig = latestSig;

        if (elapsed >= settings.maxWaitMs) {
          if (!changed && settings.autoStopNoChange) {
            state.stopRequested = true;
            updateStatus('done', `대기 시간 초과(변화 없음) → 자동 종료 (총 ${state.pageCount}장)`);
          }
          break;
        }

        await sleep(Math.max(100, pollGap - MIN_CAPTURE_GAP_MS));
      }

      if (state.stopRequested) break;

      if (latestBlob && latestSig) {
        const finalDiff = diffPercent(latestSig, prevSig);
        if (settings.autoStopNoChange && finalDiff < settings.changeThreshold) {
          updateStatus('done', `동일 화면 감지 → 자동 종료 (총 ${state.pageCount}장)`);
          break;
        }

        prevBlob = latestBlob;
        prevSig = latestSig;
        state.pageCount += 1;
        capturedThisRun += 1;

        await AutoOCRDB.savePage({
          sessionId,
          pageNumber: state.pageCount,
          imageBlob: prevBlob,
          width: prevSig.width,
          height: prevSig.height,
          timestamp: Date.now(),
          status: 'pending',
        });

        setBadge(String(state.pageCount), '#dc2626');
        updateStatus('capturing', `${state.pageCount}페이지 캡처 저장 완료`);
      }
    }

    if (state.phase !== 'done') {
      updateStatus('done', `캡처 중지됨 (총 ${state.pageCount}장 저장됨)`);
    }
    setBadge(state.pageCount > 0 ? String(state.pageCount) : '', '#16a34a');
  } catch (err) {
    const msg = err && err.message ? err.message : String(err);
    state.lastError = msg;
    updateStatus('error', `오류: ${msg}`);
    setBadge('ERR', '#dc2626');
  } finally {
    await detachDebugger(state.tabId);
    if (enteredFullscreen && tab.windowId != null) {
      try {
        await chrome.windows.update(tab.windowId, { state: prevWindowState || 'normal' });
      } catch (_) {
        // Ignore if window was closed
      }
    }
    state.running = false;
    state.stopRequested = false;
    broadcastState();

    if (settings.autoOpenStudio && state.pageCount > 0 && state.phase !== 'error') {
      openOrFocusStudio(state.sessionId).catch(() => {});
    }
  }
}

async function startCaptureOnTargetTab(tab, overrideSettings = {}) {
  if (state.running) {
    return { ok: false, error: '이미 캡처가 실행 중입니다.' };
  }
  if (!tab || tab.id == null) {
    return { ok: false, error: '대상 탭을 찾을 수 없습니다.' };
  }
  if (tab.url && /^(chrome|chrome-extension|edge|about):/i.test(tab.url)) {
    return { ok: false, error: 'Chrome 내부 페이지에서는 캡처할 수 없습니다. 일반 웹페이지에서 실행해 주세요.' };
  }

  const settings = Object.assign({}, await getSettings(), overrideSettings);
  runCaptureLoop(tab, settings); // fire and forget async loop
  return { ok: true };
}

async function startCaptureOnActiveTab(overrideSettings = {}) {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return startCaptureOnTargetTab(tab, overrideSettings);
}

async function resumeOnLastTab(overrideSettings = {}) {
  if (state.running) {
    return { ok: false, error: '이미 캡처가 실행 중입니다.' };
  }
  let targetTabId = null;
  let targetSessionId = overrideSettings.sessionId || null;

  if (targetSessionId) {
    const sess = await AutoOCRDB.getSession(targetSessionId);
    if (sess && sess.lastTabId != null) {
      targetTabId = sess.lastTabId;
    }
  }
  if (targetTabId == null) {
    const stored = await chrome.storage.local.get('lastSession');
    const last = stored && stored.lastSession;
    if (last && last.tabId != null) {
      targetTabId = last.tabId;
      if (!targetSessionId) targetSessionId = last.sessionId || null;
    }
  }

  if (targetTabId != null) {
    try {
      const tab = await chrome.tabs.get(targetTabId);
      if (tab) {
        await chrome.tabs.update(tab.id, { active: true });
        if (tab.windowId != null) {
          await chrome.windows.update(tab.windowId, { focused: true });
        }
        return startCaptureOnTargetTab(
          tab,
          Object.assign({ resumeMode: 'current', sessionId: targetSessionId }, overrideSettings)
        );
      }
    } catch (_) {
      // Tab was closed — fall back to error message
    }
  }
  return {
    ok: false,
    error: '이전 캡처 탭을 찾을 수 없습니다. 원하는 탭으로 이동한 뒤 팝업에서 [이어서 캡처]를 눌러 주세요.',
  };
}

function stopCapture() {
  if (!state.running) return { ok: false };
  state.stopRequested = true;
  updateStatus('stopping', '중지 요청됨... 현재 단계 마무리 중');
  return { ok: true };
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || !message.type) return;

  if (message.type === 'GET_STATE') {
    Promise.all([
      AutoOCRDB.listSessions(),
      AutoOCRDB.getMeta('activeSessionId', null),
    ]).then(([sessions, activeSessionId]) => {
      const currentSession =
        sessions.find((s) => s.id === (state.running ? state.sessionId : activeSessionId)) ||
        sessions[0] ||
        null;
      sendResponse({
        state: {
          running: state.running,
          tabId: state.tabId,
          sessionId: state.running ? state.sessionId : (currentSession ? currentSession.id : null),
          sessionTitle: state.running ? state.sessionTitle : (currentSession ? currentSession.title : null),
          pageCount: state.running ? state.pageCount : (currentSession ? currentSession.pageCount : 0),
          statusText: state.statusText,
          phase: state.phase,
          lastError: state.lastError,
          lastDiff: state.lastDiff,
          startedAt: state.startedAt,
          sessions: sessions.map((s) => ({
            id: s.id,
            title: s.title,
            pageCount: s.pageCount,
            doneCount: s.doneCount,
          })),
        },
      });
    });
    return true;
  }

  if (message.type === 'GET_SETTINGS') {
    getSettings().then((settings) => sendResponse({ settings }));
    return true;
  }

  if (message.type === 'SAVE_SETTINGS') {
    saveSettings(message.settings || {}).then((settings) => sendResponse({ ok: true, settings }));
    return true;
  }

  if (message.type === 'START_CAPTURE') {
    startCaptureOnActiveTab(message.settings || {}).then(sendResponse);
    return true;
  }

  if (message.type === 'RESUME_LAST_TAB') {
    resumeOnLastTab(message.settings || {}).then(sendResponse);
    return true;
  }

  if (message.type === 'STOP_CAPTURE') {
    sendResponse(stopCapture());
    return false;
  }

  if (message.type === 'OPEN_STUDIO') {
    openOrFocusStudio(message.sessionId || null).then(() => sendResponse({ ok: true }));
    return true;
  }

  if (message.type === 'CLEAR_PAGES') {
    const targetSessionId = message.sessionId || null;
    if (state.running && (!targetSessionId || targetSessionId === state.sessionId)) {
      sendResponse({ ok: false, error: '현재 캡처 중인 세션은 삭제할 수 없습니다.' });
      return false;
    }
    AutoOCRDB.clearPages(targetSessionId).then(() => {
      if (!targetSessionId || targetSessionId === state.sessionId) {
        state.pageCount = 0;
        setBadge('');
        updateStatus('idle', '대기 중');
      }
      sendResponse({ ok: true });
    });
    return true;
  }
});

chrome.commands.onCommand.addListener((command) => {
  if (command === 'toggle-capture') {
    if (state.running) {
      stopCapture();
    } else {
      startCaptureOnActiveTab();
    }
  }
});
