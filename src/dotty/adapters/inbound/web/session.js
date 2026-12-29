/** What a tab of the browser keeps to show its graphs again after a reload. */

const KEY = "dotty.tabs";
const STORE = "handles";

/** Keep a session in this tab of the browser. Closing the tab forgets it. */
export function keep_session(session) {
  try {
    sessionStorage.setItem(KEY, JSON.stringify(session));
  } catch (error) {
    // Better nothing than older graphs.
    sessionStorage.removeItem(KEY);
    console.warn(`The graphs will not survive a reload: ${error.message}`);
  }
}

/** Return the session of this tab of the browser, or null. */
export function kept_session() {
  return JSON.parse(sessionStorage.getItem(KEY));
}

/** Run one request on the file handles, which only IndexedDB can keep. */
async function on_handles(mode, ask) {
  const result = (request) => new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
  const opening = indexedDB.open("dotty", 1);
  opening.onupgradeneeded = () => opening.result.createObjectStore(STORE);
  const database = await result(opening);
  try {
    return await result(ask(database.transaction(STORE, mode).objectStore(STORE)));
  } finally {
    database.close();
  }
}

/** Keep the handle of a file, and return the key to find it, or null. */
export async function keep_handle(handle) {
  if (!handle) return null;
  const key = `${Date.now()}-${Math.random()}`;
  try {
    await on_handles("readwrite", (store) => store.put(handle, key));
    return key;
  } catch (error) {
    console.warn(`Saving will ask for a place after a reload: ${error.message}`);
    return null;
  }
}

/** Return the handle kept under a key, or null. */
export async function kept_handle(key) {
  if (!key) return null;
  try {
    return (await on_handles("readonly", (store) => store.get(key))) ?? null;
  } catch (error) {
    console.warn(`The file is not known any more: ${error.message}`);
    return null;
  }
}
