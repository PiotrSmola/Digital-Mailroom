import { isApiError } from './errors';
import { restRequest } from './http';
import type { LoginRequest, User } from './types';

/** The signed-in user, or null when there is no valid session (401). */
export async function getMe(signal?: AbortSignal): Promise<User | null> {
  try {
    return await restRequest<User>('GET', '/api/auth/me', { signal, endsSessionOn401: false });
  } catch (error) {
    if (isApiError(error, 'not_authenticated')) return null;
    throw error;
  }
}

/** Signs in; the server sets the session cookie. `invalid_credentials` on a wrong pair. */
export function login(credentials: LoginRequest): Promise<User> {
  return restRequest<User>('POST', '/api/auth/login', { json: credentials, endsSessionOn401: false });
}

/** Clears the session cookie (always 204). */
export function logout(): Promise<void> {
  return restRequest<undefined>('POST', '/api/auth/logout', { endsSessionOn401: false });
}
