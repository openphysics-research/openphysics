import * as fs from "node:fs";
import * as path from "node:path";

/**
 * Cross-window provision mutex.
 *
 * Two VS Code windows (or two editors sharing the backend home) must not
 * provision concurrently. `mkdir` is atomic on every target platform. A lock
 * is reclaimed when its owner pid is gone; the age check is only a backstop
 * for the rare case where a crashed owner's pid was recycled by an unrelated
 * process (so `pidAlive` reports a false positive forever). It is deliberately
 * far longer than any real provision — a slow first-run download must never be
 * mistaken for a stale lock and reclaimed out from under a live holder.
 */

const STALE_AFTER_MS = 6 * 60 * 60 * 1000;

/** A live owner holds the lock: the caller should wait, not retry. */
export class BootstrapLockHeldError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "BootstrapLockHeldError";
  }
}

/**
 * The lock could not be taken even after reclaiming a dead owner's. Nobody is
 * coming, so this is a real failure (a permission problem, a stuck mount, a
 * third process racing the reclaim) rather than contention — telling the user
 * to wait for a holder that does not exist would be a false statement.
 */
export class BootstrapLockUnavailableError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "BootstrapLockUnavailableError";
  }
}

/** Whether an error means "someone else is working; wait for them". */
export function isLockHeld(error: unknown): boolean {
  return error instanceof BootstrapLockHeldError;
}

interface LockInfo {
  pid: number;
  acquired_at: string;
}

export interface BootstrapLock {
  release(): void;
}

function pidAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === "EPERM";
  }
}

export function acquireBootstrapLock(lockDir: string, ownerPid: number = process.pid): BootstrapLock {
  const dir = path.join(lockDir, "bootstrap.lock");
  const infoPath = path.join(dir, "owner.json");
  fs.mkdirSync(lockDir, { recursive: true });
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      fs.mkdirSync(dir);
      fs.writeFileSync(infoPath, JSON.stringify({ pid: ownerPid, acquired_at: new Date().toISOString() }));
      return {
        release() {
          try {
            fs.rmSync(dir, { recursive: true, force: true });
          } catch {
            // Releasing best-effort; a leftover lock is reclaimed via staleness.
          }
        },
      };
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") {
        throw error;
      }
      let info: LockInfo | undefined;
      try {
        info = JSON.parse(fs.readFileSync(infoPath, "utf8")) as LockInfo;
      } catch {
        info = undefined;
      }
      const age = info ? Date.now() - Date.parse(info.acquired_at) : Number.POSITIVE_INFINITY;
      const ownerDead = !info || !pidAlive(info.pid);
      if (ownerDead || age > STALE_AFTER_MS) {
        fs.rmSync(dir, { recursive: true, force: true });
        continue; // retry the mkdir once after reclaiming
      }
      // The holder may be this very process (a second gesture in the same
      // window), so the message must not claim another window is responsible.
      throw new BootstrapLockHeldError(
        `OpenPhysics setup is already running (pid ${info?.pid ?? "unknown"}). `
          + `Waiting for it to finish.`
      );
    }
  }
  throw new BootstrapLockUnavailableError(
    "Could not acquire the backend setup lock after reclaiming a stale one."
  );
}
