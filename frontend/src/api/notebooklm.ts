const API_BASE = '/api';

export interface NotebookLMStatus {
  session_saved: boolean;
  reachable: boolean;
  error: string | null;
}

export interface NotebookEntry {
  id: string;
  title: string;
}

export interface NotebookLMLinkEntry {
  id: number;
  collection_id: number;
  notebook_id: string;
  notebook_title: string;
  status: 'linked' | 'syncing' | 'error';
  error_message: string | null;
  last_synced_at: string | null;
  created_at: string;
}

async function jsonOrThrow<T>(res: Response, fallback: string): Promise<T> {
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error((err as { detail?: string }).detail || fallback);
  }
  return res.json();
}

export async function getNotebookLMStatus(): Promise<NotebookLMStatus> {
  return jsonOrThrow(await fetch(`${API_BASE}/notebooklm/status`), 'Status failed');
}

export async function listNotebooks(): Promise<NotebookEntry[]> {
  return jsonOrThrow(await fetch(`${API_BASE}/notebooklm/notebooks`), 'List failed');
}

export async function listNotebookLinks(
  collectionId: number,
): Promise<NotebookLMLinkEntry[]> {
  return jsonOrThrow(
    await fetch(`${API_BASE}/materias/${collectionId}/notebooklm-links`),
    'List links failed',
  );
}

export async function createNotebookLink(
  collectionId: number,
  notebookId: string,
): Promise<NotebookLMLinkEntry> {
  return jsonOrThrow(
    await fetch(`${API_BASE}/materias/${collectionId}/notebooklm-links`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ notebook_id: notebookId }),
    }),
    'Link failed',
  );
}

export async function deleteNotebookLink(
  collectionId: number,
  linkId: number,
): Promise<void> {
  const res = await fetch(
    `${API_BASE}/materias/${collectionId}/notebooklm-links/${linkId}`,
    { method: 'DELETE' },
  );
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error((err as { detail?: string }).detail || 'Unlink failed');
  }
}

export async function syncNotebookLink(linkId: number): Promise<void> {
  const res = await fetch(`${API_BASE}/notebooklm-links/${linkId}/sync`, {
    method: 'POST',
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error((err as { detail?: string }).detail || 'Sync failed');
  }
}
