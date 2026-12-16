import type { ProjectCreated } from '../api/types';

/**
 * In-memory handoff from the start screen upload to the setup flow.
 * Never persisted (no storage): a refresh simply falls back to the saved
 * project/review state from the local API.
 */
let pendingCreated: ProjectCreated | null = null;

export function setPendingCreated(value: ProjectCreated | null): void {
  pendingCreated = value;
}

export function getPendingCreated(projectId: string): ProjectCreated | null {
  if (pendingCreated && pendingCreated.project.id === projectId) return pendingCreated;
  return null;
}

export function clearPendingCreated(): void {
  pendingCreated = null;
}
