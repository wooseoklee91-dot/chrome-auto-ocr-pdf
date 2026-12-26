// Shared IndexedDB helper for Auto Capture → OCR PDF
// Supports multiple independent capture/OCR sessions (books) in parallel.
// Works in both MV3 Service Worker and extension pages (studio.html / popup.html).

(function (global) {
  const DB_NAME = 'auto_ocr_pdf_db';
  const DB_VERSION = 2;
  const STORE_PAGES = 'pages';
  const STORE_META = 'meta';
  const STORE_SESSIONS = 'sessions';
  const LEGACY_SESSION_ID = 'session-default';

  let dbPromise = null;

  function openDB() {
    if (dbPromise) return dbPromise;
    dbPromise = new Promise((resolve, reject) => {
      const request = indexedDB.open(DB_NAME, DB_VERSION);

      request.onupgradeneeded = (event) => {
        const db = event.target.result;
        const tx = event.target.transaction;

        if (!db.objectStoreNames.contains(STORE_PAGES)) {
          const store = db.createObjectStore(STORE_PAGES, {
            keyPath: 'id',
            autoIncrement: true,
          });
          store.createIndex('pageNumber', 'pageNumber', { unique: false });
          store.createIndex('timestamp', 'timestamp', { unique: false });
          store.createIndex('sessionId', 'sessionId', { unique: false });
        } else {
          const store = tx.objectStore(STORE_PAGES);
          if (!store.indexNames.contains('sessionId')) {
            store.createIndex('sessionId', 'sessionId', { unique: false });
          }
        }

        if (!db.objectStoreNames.contains(STORE_META)) {
          db.createObjectStore(STORE_META, { keyPath: 'key' });
        }

        if (!db.objectStoreNames.contains(STORE_SESSIONS)) {
          const sStore = db.createObjectStore(STORE_SESSIONS, { keyPath: 'id' });
          sStore.createIndex('updatedAt', 'updatedAt', { unique: false });
        }
      };

      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    return dbPromise;
  }

  function generateSessionId() {
    return `s_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
  }

  function sanitizeTitle(title) {
    const cleaned = String(title || '').replace(/[\\/:*?"<>|]+/g, '_').trim();
    return cleaned || 'capture_ocr';
  }

  function normalizeSessionId(sessionId) {
    return sessionId || LEGACY_SESSION_ID;
  }

  async function ensureSession(id, title = '기존 캡처') {
    const sid = normalizeSessionId(id);
    const db = await openDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_SESSIONS, 'readwrite');
      const store = tx.objectStore(STORE_SESSIONS);
      const getReq = store.get(sid);
      getReq.onsuccess = () => {
        if (getReq.result) {
          resolve(getReq.result);
          return;
        }
        const now = Date.now();
        const session = {
          id: sid,
          title: sanitizeTitle(title),
          createdAt: now,
          updatedAt: now,
          lastTabId: null,
          lastWindowId: null,
        };
        const putReq = store.put(session);
        putReq.onsuccess = () => resolve(session);
        putReq.onerror = () => reject(putReq.error);
      };
      getReq.onerror = () => reject(getReq.error);
    });
  }

  async function createSession(title = '새 캡처', extra = {}) {
    const db = await openDB();
    const now = Date.now();
    const session = {
      id: generateSessionId(),
      title: sanitizeTitle(title),
      createdAt: now,
      updatedAt: now,
      lastTabId: extra.lastTabId != null ? extra.lastTabId : null,
      lastWindowId: extra.lastWindowId != null ? extra.lastWindowId : null,
    };
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_SESSIONS, 'readwrite');
      const req = tx.objectStore(STORE_SESSIONS).put(session);
      req.onsuccess = () => resolve(session);
      req.onerror = () => reject(req.error);
    });
  }

  async function getSession(id) {
    if (!id) return null;
    const db = await openDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_SESSIONS, 'readonly');
      const req = tx.objectStore(STORE_SESSIONS).get(id);
      req.onsuccess = () => resolve(req.result || null);
      req.onerror = () => reject(req.error);
    });
  }

  async function updateSession(id, patch) {
    const sid = normalizeSessionId(id);
    const db = await openDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_SESSIONS, 'readwrite');
      const store = tx.objectStore(STORE_SESSIONS);
      const getReq = store.get(sid);
      getReq.onsuccess = () => {
        const existing = getReq.result || {
          id: sid,
          title: '기존 캡처',
          createdAt: Date.now(),
          updatedAt: Date.now(),
        };
        const updated = Object.assign({}, existing, patch, {
          updatedAt: patch.updatedAt || Date.now(),
        });
        const putReq = store.put(updated);
        putReq.onsuccess = () => resolve(updated);
        putReq.onerror = () => reject(putReq.error);
      };
      getReq.onerror = () => reject(getReq.error);
    });
  }

  async function listSessions() {
    const db = await openDB();
    const [sessions, allPages, defaultTitle] = await Promise.all([
      new Promise((resolve, reject) => {
        const tx = db.transaction(STORE_SESSIONS, 'readonly');
        const req = tx.objectStore(STORE_SESSIONS).getAll();
        req.onsuccess = () => resolve(req.result || []);
        req.onerror = () => reject(req.error);
      }),
      new Promise((resolve, reject) => {
        const tx = db.transaction(STORE_PAGES, 'readonly');
        const req = tx.objectStore(STORE_PAGES).getAll();
        req.onsuccess = () => resolve(req.result || []);
        req.onerror = () => reject(req.error);
      }),
      getMeta('defaultTitle', '기존 캡처'),
    ]);

    const map = new Map();
    for (const s of sessions) {
      map.set(s.id, Object.assign({}, s, { pageCount: 0, doneCount: 0 }));
    }

    // Count pages per session & auto-surface any legacy v1 pages without sessionId
    for (const p of allPages) {
      const sid = normalizeSessionId(p.sessionId);
      if (!map.has(sid)) {
        const legacy = await ensureSession(sid, defaultTitle || '기존 캡처');
        map.set(sid, Object.assign({}, legacy, { pageCount: 0, doneCount: 0 }));
      }
      const entry = map.get(sid);
      entry.pageCount += 1;
      if (p.status === 'done' && p.pdfBlob) {
        entry.doneCount += 1;
      }
      if (p.timestamp && p.timestamp > (entry.updatedAt || 0)) {
        entry.updatedAt = p.timestamp;
      }
    }

    return Array.from(map.values()).sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0));
  }

  async function savePage(page) {
    const db = await openDB();
    const sid = normalizeSessionId(page.sessionId);
    const ts = page.timestamp || Date.now();
    return new Promise((resolve, reject) => {
      const tx = db.transaction([STORE_PAGES, STORE_SESSIONS], 'readwrite');
      const pStore = tx.objectStore(STORE_PAGES);
      const req = pStore.add({
        sessionId: sid,
        pageNumber: page.pageNumber,
        imageBlob: page.imageBlob,
        width: page.width || 0,
        height: page.height || 0,
        timestamp: ts,
        status: page.status || 'pending',
        ocrText: page.ocrText || '',
        pdfBlob: page.pdfBlob || null,
        error: page.error || null,
      });
      // Touch session updatedAt
      const sStore = tx.objectStore(STORE_SESSIONS);
      const sReq = sStore.get(sid);
      sReq.onsuccess = () => {
        if (sReq.result) {
          sReq.result.updatedAt = ts;
          sStore.put(sReq.result);
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  async function getAllPages(sessionId) {
    const db = await openDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_PAGES, 'readonly');
      const req = tx.objectStore(STORE_PAGES).getAll();
      req.onsuccess = () => {
        let rows = req.result || [];
        if (sessionId) {
          const target = normalizeSessionId(sessionId);
          rows = rows.filter((r) => normalizeSessionId(r.sessionId) === target);
        }
        rows.sort((a, b) => a.pageNumber - b.pageNumber || a.id - b.id);
        resolve(rows);
      };
      req.onerror = () => reject(req.error);
    });
  }

  async function getPageCount(sessionId) {
    if (!sessionId) {
      const db = await openDB();
      return new Promise((resolve, reject) => {
        const tx = db.transaction(STORE_PAGES, 'readonly');
        const req = tx.objectStore(STORE_PAGES).count();
        req.onsuccess = () => resolve(req.result || 0);
        req.onerror = () => reject(req.error);
      });
    }
    const rows = await getAllPages(sessionId);
    return rows.length;
  }

  async function getPage(id) {
    const db = await openDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_PAGES, 'readonly');
      const req = tx.objectStore(STORE_PAGES).get(id);
      req.onsuccess = () => resolve(req.result || null);
      req.onerror = () => reject(req.error);
    });
  }

  async function updatePage(id, patch) {
    const db = await openDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_PAGES, 'readwrite');
      const store = tx.objectStore(STORE_PAGES);
      const getReq = store.get(id);
      getReq.onsuccess = () => {
        const existing = getReq.result;
        if (!existing) {
          resolve(null);
          return;
        }
        const updated = Object.assign({}, existing, patch);
        const putReq = store.put(updated);
        putReq.onsuccess = () => resolve(updated);
        putReq.onerror = () => reject(putReq.error);
      };
      getReq.onerror = () => reject(getReq.error);
    });
  }

  async function deletePage(id) {
    const db = await openDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_PAGES, 'readwrite');
      const req = tx.objectStore(STORE_PAGES).delete(id);
      req.onsuccess = () => resolve(true);
      req.onerror = () => reject(req.error);
    });
  }

  async function clearPages(sessionId) {
    const db = await openDB();
    if (!sessionId) {
      return new Promise((resolve, reject) => {
        const tx = db.transaction([STORE_PAGES, STORE_SESSIONS], 'readwrite');
        tx.objectStore(STORE_PAGES).clear();
        tx.objectStore(STORE_SESSIONS).clear();
        tx.oncomplete = () => resolve(true);
        tx.onerror = () => reject(tx.error);
      });
    }
    const target = normalizeSessionId(sessionId);
    const pages = await getAllPages(target);
    return new Promise((resolve, reject) => {
      const tx = db.transaction([STORE_PAGES, STORE_SESSIONS], 'readwrite');
      const pStore = tx.objectStore(STORE_PAGES);
      for (const p of pages) {
        pStore.delete(p.id);
      }
      tx.objectStore(STORE_SESSIONS).delete(target);
      tx.oncomplete = () => resolve(true);
      tx.onerror = () => reject(tx.error);
    });
  }

  async function setMeta(key, value) {
    const db = await openDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_META, 'readwrite');
      const req = tx.objectStore(STORE_META).put({ key, value });
      req.onsuccess = () => resolve(true);
      req.onerror = () => reject(req.error);
    });
  }

  async function getMeta(key, fallback = null) {
    const db = await openDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_META, 'readonly');
      const req = tx.objectStore(STORE_META).get(key);
      req.onsuccess = () => resolve(req.result ? req.result.value : fallback);
      req.onerror = () => reject(req.error);
    });
  }

  global.AutoOCRDB = {
    LEGACY_SESSION_ID,
    openDB,
    ensureSession,
    createSession,
    getSession,
    updateSession,
    listSessions,
    savePage,
    getAllPages,
    getPageCount,
    getPage,
    updatePage,
    deletePage,
    clearPages,
    setMeta,
    getMeta,
  };
})(self);
