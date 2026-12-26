const LEGACY_COLAB_URL = 'https://colab.research.google.com/';
const DEFAULT_COLAB_URL = 'https://colab.research.google.com/github/wooseoklee91-dot/chrome-auto-ocr-pdf/blob/main/colab_ocr_pdf.ipynb';
const LOCAL_STUDIO_URL = 'http://127.0.0.1:8765';

const els = {
  totalPagesBadge: document.getElementById('totalPagesBadge'),
  sessionCountBadge: document.getElementById('sessionCountBadge'),
  sessionSelect: document.getElementById('sessionSelect'),
  filenameInput: document.getElementById('filenameInput'),
  sendToLocalStudioBtn: document.getElementById('sendToLocalStudioBtn'),
  sendToColabBtn: document.getElementById('sendToColabBtn'),
  quickPdfBtn: document.getElementById('quickPdfBtn'),
  downloadNotebookBtn: document.getElementById('downloadNotebookBtn'),
  resumeCaptureBtn: document.getElementById('resumeCaptureBtn'),
  dedupeBtn: document.getElementById('dedupeBtn'),
  refreshBtn: document.getElementById('refreshBtn'),
  clearAllBtn: document.getElementById('clearAllBtn'),
  colabUrlInput: document.getElementById('colabUrlInput'),
  saveColabUrlBtn: document.getElementById('saveColabUrlBtn'),
  progressPanel: document.getElementById('progressPanel'),
  progressTitle: document.getElementById('progressTitle'),
  progressMeta: document.getElementById('progressMeta'),
  progressBarFill: document.getElementById('progressBarFill'),
  progressDetail: document.getElementById('progressDetail'),
  emptyState: document.getElementById('emptyState'),
  pageGrid: document.getElementById('pageGrid'),
  previewModal: document.getElementById('previewModal'),
  modalBackdrop: document.getElementById('modalBackdrop'),
  modalTitle: document.getElementById('modalTitle'),
  modalImage: document.getElementById('modalImage'),
  modalCloseBtn: document.getElementById('modalCloseBtn'),
};

let pages = [];
let sessionsList = [];
let currentSessionId = null;
let objectUrls = new Map();
let isBusy = false;

function revokeAllUrls() {
  for (const url of objectUrls.values()) {
    URL.revokeObjectURL(url);
  }
  objectUrls.clear();
}

function getSafeFilename(suffix = '_image.pdf') {
  const raw = (els.filenameInput.value || 'capture').replace(/[\\/:*?"<>|]+/g, '_').trim();
  const base = raw.replace(/\.pdf$/i, '') || 'capture';
  return `${base}${suffix}`;
}

function getTargetColabUrl() {
  const val = (els.colabUrlInput.value || '').trim();
  if (/^https?:\/\//i.test(val)) return val;
  return DEFAULT_COLAB_URL;
}

function triggerDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

function updateStats() {
  els.totalPagesBadge.textContent = `총 ${pages.length}장`;
  els.sessionCountBadge.textContent = `세션 ${sessionsList.length}개`;
  const hasPages = pages.length > 0;
  els.emptyState.classList.toggle('hidden', hasPages);
  els.sendToLocalStudioBtn.disabled = !hasPages || isBusy;
  els.sendToColabBtn.disabled = !hasPages || isBusy;
  els.quickPdfBtn.disabled = !hasPages || isBusy;
  els.dedupeBtn.disabled = pages.length < 2 || isBusy;
  els.clearAllBtn.disabled = !currentSessionId || isBusy;
}

function setProgress(title, meta, percent, detail) {
  els.progressPanel.classList.remove('hidden');
  els.progressTitle.textContent = title;
  els.progressMeta.textContent = meta;
  els.progressBarFill.style.width = `${Math.max(0, Math.min(100, percent))}%`;
  els.progressDetail.textContent = detail;
}

function renderGrid() {
  revokeAllUrls();
  els.pageGrid.innerHTML = '';

  pages.forEach((p, idx) => {
    const card = document.createElement('article');
    card.className = 'card';
    card.dataset.id = String(p.id);

    const imgUrl = URL.createObjectURL(p.imageBlob);
    objectUrls.set(p.id, imgUrl);

    const thumb = document.createElement('div');
    thumb.className = 'card-thumb';
    thumb.addEventListener('click', () => openModal(p, idx + 1));

    const img = document.createElement('img');
    img.src = imgUrl;
    img.loading = 'lazy';
    img.alt = `페이지 ${idx + 1}`;

    const pageBadge = document.createElement('span');
    pageBadge.className = 'page-badge';
    pageBadge.textContent = `#${idx + 1}`;

    thumb.appendChild(img);
    thumb.appendChild(pageBadge);

    const body = document.createElement('div');
    body.className = 'card-body';

    const actions = document.createElement('div');
    actions.className = 'card-actions';

    const dims = document.createElement('span');
    dims.textContent = p.width && p.height ? `${p.width}×${p.height}` : '';

    const delBtn = document.createElement('button');
    delBtn.className = 'icon-btn';
    delBtn.textContent = '삭제';
    delBtn.disabled = isBusy;
    delBtn.addEventListener('click', async () => {
      await AutoOCRDB.deletePage(p.id);
      await loadPages();
    });

    actions.appendChild(dims);
    actions.appendChild(delBtn);

    body.appendChild(actions);
    card.appendChild(thumb);
    card.appendChild(body);
    els.pageGrid.appendChild(card);
  });

  updateStats();
}

function openModal(page, displayIndex) {
  els.modalTitle.textContent = `페이지 #${displayIndex} 미리보기`;
  els.modalImage.src = objectUrls.get(page.id) || '';
  els.previewModal.classList.remove('hidden');
}

function closeModal() {
  els.previewModal.classList.add('hidden');
}

els.modalCloseBtn.addEventListener('click', closeModal);
els.modalBackdrop.addEventListener('click', closeModal);

async function refreshSessionsDropdown(preferredId = null) {
  sessionsList = await AutoOCRDB.listSessions();
  if (sessionsList.length === 0) {
    currentSessionId = null;
    els.sessionSelect.innerHTML = '<option value="">세션 없음</option>';
    return;
  }

  if (preferredId && sessionsList.some((s) => s.id === preferredId)) {
    currentSessionId = preferredId;
  } else if (!currentSessionId || !sessionsList.some((s) => s.id === currentSessionId)) {
    currentSessionId = sessionsList[0].id;
  }

  els.sessionSelect.innerHTML = '';
  for (const s of sessionsList) {
    const opt = document.createElement('option');
    opt.value = s.id;
    const shortTitle = s.title.length > 26 ? `${s.title.slice(0, 26)}…` : s.title;
    opt.textContent = `${shortTitle} (${s.pageCount}장)`;
    if (s.id === currentSessionId) opt.selected = true;
    els.sessionSelect.appendChild(opt);
  }

  const active = sessionsList.find((s) => s.id === currentSessionId);
  if (active) {
    els.filenameInput.value = active.title || 'capture';
  }
}

async function loadPages() {
  await refreshSessionsDropdown(currentSessionId);
  pages = currentSessionId ? await AutoOCRDB.getAllPages(currentSessionId) : [];
  renderGrid();
}

async function buildImagePdfBlob() {
  setProgress('PDF 병합 중...', `0 / ${pages.length}`, 5, '캡처한 이미지를 단일 PDF로 묶고 있습니다...');
  const doc = await PDFLib.PDFDocument.create();
  const titleBase = getSafeFilename('').trim() || 'capture';
  doc.setTitle(titleBase);

  for (let i = 0; i < pages.length; i++) {
    const p = pages[i];
    const bytes = new Uint8Array(await p.imageBlob.arrayBuffer());
    const embedded =
      p.imageBlob.type === 'image/jpeg'
        ? await doc.embedJpg(bytes)
        : await doc.embedPng(bytes);
    const page = doc.addPage([embedded.width, embedded.height]);
    page.drawImage(embedded, {
      x: 0,
      y: 0,
      width: embedded.width,
      height: embedded.height,
    });

    if (i === pages.length - 1 || i % 5 === 0) {
      setProgress(
        'PDF 병합 중...',
        `${i + 1} / ${pages.length}`,
        Math.round(((i + 1) / pages.length) * 90),
        `#${i + 1} 페이지 추가 완료`
      );
    }
  }

  const finalBytes = await doc.save();
  return new Blob([finalBytes], { type: 'application/pdf' });
}

async function sendToLocalStudio() {
  if (isBusy || pages.length === 0) return;
  isBusy = true;
  updateStats();

  try {
    const pdfBlob = await buildImagePdfBlob();
    const filename = getSafeFilename('_image.pdf');

    let serverUp = false;
    try {
      const ping = await fetch(`${LOCAL_STUDIO_URL}/api/health`, { method: 'GET' });
      serverUp = ping.ok;
    } catch (_) {
      serverUp = false;
    }

    if (!serverUp) {
      triggerDownload(pdfBlob, filename);
      setProgress(
        '로컬 Studio가 꺼져 있어 파일로 저장했습니다',
        `${pages.length}장`,
        100,
        `바탕화면의 [Book OCR Studio] 아이콘을 더블클릭해 실행한 뒤, 방금 저장된 "${filename}" 파일을 끌어다 놓으세요.`
      );
      return;
    }

    setProgress('로컬 Studio로 전송 중...', `${pages.length}장`, 95, '내 PC 병렬 OCR 대기열에 추가하고 있습니다...');
    const fd = new FormData();
    fd.append('file', pdfBlob, filename);

    const res = await fetch(`${LOCAL_STUDIO_URL}/api/upload`, {
      method: 'POST',
      body: fd,
    });
    if (!res.ok) {
      throw new Error(`로컬 Studio 업로드 실패 (HTTP ${res.status})`);
    }
    const data = await res.json();
    const bookUrl = `${LOCAL_STUDIO_URL}/?book=${encodeURIComponent(data.book_name || '')}`;
    chrome.tabs.create({ url: bookUrl, active: true });
    setProgress(
      '로컬 Studio 전송 완료!',
      `${pages.length}장`,
      100,
      `열린 Book OCR Studio 탭에서 실시간 변환 진행 상황과 목차 편집을 확인하세요.`
    );
  } catch (err) {
    setProgress('오류 발생', '', 0, err && err.message ? err.message : String(err));
  } finally {
    isBusy = false;
    updateStats();
  }
}

async function buildAndDownloadImagePdf(openColabAfter = false) {
  if (isBusy || pages.length === 0) return;
  isBusy = true;
  updateStats();

  try {
    const pdfBlob = await buildImagePdfBlob();
    const filename = getSafeFilename('_image.pdf');
    triggerDownload(pdfBlob, filename);

    if (openColabAfter) {
      const colabUrl = getTargetColabUrl();
      chrome.tabs.create({ url: colabUrl, active: true });
      setProgress(
        'Colab으로 넘기기 완료!',
        `${pages.length}장`,
        100,
        `① "${filename}" 다운로드 완료 (Ctrl+J 확인) → ② 열린 Colab 탭에서 이 파일을 업로드해 GPU OCR을 실행하세요.`
      );
    } else {
      setProgress('이미지 PDF 저장 완료!', `${pages.length}장`, 100, `"${filename}" 다운로드 완료 (Ctrl+J 확인)`);
    }
  } catch (err) {
    setProgress('오류 발생', '', 0, err && err.message ? err.message : String(err));
  } finally {
    isBusy = false;
    updateStats();
  }
}

async function computeBlobSignature(blob) {
  const W = 128;
  const H = 72;
  const bitmap = await createImageBitmap(blob);
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  ctx.drawImage(bitmap, 0, 0, W, H);
  bitmap.close();
  const data = ctx.getImageData(0, 0, W, H).data;
  const gray = new Uint8Array(W * H);
  for (let i = 0, j = 0; i < data.length; i += 4, j++) {
    gray[j] = (data[i] * 0.299 + data[i + 1] * 0.587 + data[i + 2] * 0.114) | 0;
  }
  return gray;
}

function signatureDiffPercent(a, b) {
  let sum = 0;
  for (let i = 0; i < a.length; i++) sum += Math.abs(a[i] - b[i]);
  return (sum / (a.length * 255)) * 100;
}

async function removeDuplicatePages() {
  if (isBusy || pages.length < 2) return;
  isBusy = true;
  updateStats();
  try {
    setProgress('중복 페이지 검사 중...', `0 / ${pages.length}`, 10, '연속된 페이지 이미지를 비교하고 있습니다...');
    let prevSig = await computeBlobSignature(pages[0].imageBlob);
    const dupIds = [];

    for (let i = 1; i < pages.length; i++) {
      const sig = await computeBlobSignature(pages[i].imageBlob);
      const diff = signatureDiffPercent(sig, prevSig);
      if (diff < 0.45) {
        dupIds.push(pages[i].id);
      } else {
        prevSig = sig;
      }
      if (i === pages.length - 1 || i % 5 === 0) {
        setProgress(
          '중복 페이지 검사 중...',
          `${i + 1} / ${pages.length}`,
          Math.round(((i + 1) / pages.length) * 90),
          `발견된 중복 페이지: ${dupIds.length}장`
        );
      }
    }

    if (dupIds.length === 0) {
      setProgress('중복 검사 완료', `${pages.length}장`, 100, '연속 중복된 페이지가 없습니다.');
      return;
    }

    if (!confirm(`연속으로 중복된 페이지 ${dupIds.length}장을 발견했습니다. 삭제할까요?`)) {
      setProgress('중복 검사 취소', `${pages.length}장`, 0, '삭제하지 않고 유지했습니다.');
      return;
    }

    for (const id of dupIds) {
      await AutoOCRDB.deletePage(id);
    }
    await loadPages();
    setProgress('중복 페이지 제거 완료', `남은 ${pages.length}장`, 100, `중복 ${dupIds.length}장을 제거했습니다.`);
  } catch (err) {
    setProgress('오류 발생', '', 0, err && err.message ? err.message : String(err));
  } finally {
    isBusy = false;
    updateStats();
  }
}

async function downloadColabNotebook() {
  try {
    const res = await fetch(chrome.runtime.getURL('colab_ocr_pdf.ipynb'));
    const blob = await res.blob();
    triggerDownload(blob, 'colab_ocr_pdf.ipynb');
    setProgress(
      'Colab 노트북 다운로드 완료!',
      '',
      100,
      'colab_ocr_pdf.ipynb 파일을 Google Colab에 업로드한 뒤 주소창 URL을 위 입력칸에 저장해 두세요.'
    );
  } catch (err) {
    setProgress('노트북 다운로드 실패', '', 0, err && err.message ? err.message : String(err));
  }
}

els.sendToLocalStudioBtn.addEventListener('click', sendToLocalStudio);
els.sendToColabBtn.addEventListener('click', () => buildAndDownloadImagePdf(true));
els.quickPdfBtn.addEventListener('click', () => buildAndDownloadImagePdf(false));
els.downloadNotebookBtn.addEventListener('click', downloadColabNotebook);
els.dedupeBtn.addEventListener('click', removeDuplicatePages);
els.refreshBtn.addEventListener('click', loadPages);

els.saveColabUrlBtn.addEventListener('click', async () => {
  const url = (els.colabUrlInput.value || '').trim() || DEFAULT_COLAB_URL;
  await chrome.runtime.sendMessage({ type: 'SAVE_SETTINGS', settings: { colabUrl: url } });
  setProgress('Colab URL 저장됨', '', 100, `앞으로 [PDF 생성 & Colab으로 넘기기] 클릭 시 ${url} 이 열립니다.`);
});

els.resumeCaptureBtn.addEventListener('click', () => {
  chrome.runtime.sendMessage({ type: 'RESUME_LAST_TAB', settings: { sessionId: currentSessionId } }, (res) => {
    if (!res || !res.ok) {
      alert((res && res.error) || '이전 캡처 탭을 찾을 수 없습니다. 원하는 탭으로 이동한 뒤 확장 프로그램 팝업에서 [이어서 캡처]를 눌러 주세요.');
    }
  });
});

els.sessionSelect.addEventListener('change', async () => {
  const nextId = els.sessionSelect.value || null;
  if (!nextId || nextId === currentSessionId) return;
  currentSessionId = nextId;
  const url = new URL(location.href);
  url.searchParams.set('session', currentSessionId);
  history.replaceState(null, '', url.toString());
  await loadPages();
});

els.clearAllBtn.addEventListener('click', async () => {
  if (!currentSessionId) return;
  const cur = sessionsList.find((s) => s.id === currentSessionId);
  const label = cur ? `"${cur.title}" (${cur.pageCount}장)` : '현재 세션';
  if (!confirm(`${label} 페이지만 삭제할까요?\n다른 책의 캡처 데이터는 유지됩니다.`)) return;
  await AutoOCRDB.clearPages(currentSessionId);
  currentSessionId = null;
  await loadPages();
  els.progressPanel.classList.add('hidden');
});

(async function init() {
  const params = new URLSearchParams(location.search);
  const requestedSession = params.get('session') || null;
  const [activeId, settingsRes] = await Promise.all([
    AutoOCRDB.getMeta('activeSessionId', null),
    new Promise((resolve) => chrome.runtime.sendMessage({ type: 'GET_SETTINGS' }, resolve)),
  ]);
  currentSessionId = requestedSession || activeId || null;

  if (settingsRes && settingsRes.settings && settingsRes.settings.colabUrl && settingsRes.settings.colabUrl !== LEGACY_COLAB_URL) {
    els.colabUrlInput.value = settingsRes.settings.colabUrl;
  } else {
    els.colabUrlInput.value = DEFAULT_COLAB_URL;
  }

  await loadPages();
})();
