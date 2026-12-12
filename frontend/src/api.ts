import type { MediaAttachment } from './types';

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

export async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch('/api' + path, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return readResponse<T>(response);
}

export async function uploadAttachment(postId: string, file: File): Promise<MediaAttachment> {
  const response = await fetch('/api/posts/' + postId + '/media?' + new URLSearchParams({ filename: file.name }), {
    method: 'POST',
    headers: { 'Content-Type': file.type || 'application/octet-stream' },
    body: file,
  });
  return readResponse<MediaAttachment>(response);
}

async function readResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const details: { message?: string; fields?: { field: string; message: string }[] } =
      await response.json().catch(() => ({}));
    const fields = details.fields?.map(({ field, message }) => field + ' — ' + message).join('; ');
    throw new ApiError(response.status, fields || details.message || 'The request failed. Try again.');
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export function messageFor(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  return 'Could not reach OmniStudio. Check your connection and try again.';
}
