export interface SkillSourceChangeActions {
  /** Synchronously invalidate the diagnostics coordinator before launching reads. */
  invalidateDiagnostics?: () => void | Promise<void>;
  /** Preferred lightweight workshop refresh. It must not fetch diagnostics. */
  refreshFast?: () => void | Promise<void>;
  /** Ask the diagnostics coordinator to coalesce a fresh read after fast prep. */
  scheduleDiagnostics?: () => void | Promise<void>;
  /** @deprecated Use refreshFast. Kept until extension-shell wiring moves over. */
  refreshWorkshop?: () => void | Promise<void>;
  /** @deprecated Use scheduleDiagnostics. Kept until extension-shell wiring moves over. */
  refreshProblems?: () => void | Promise<void>;
  refreshCatalog: () => void | Promise<void>;
  composeFixture?: () => void | Promise<void>;
  reportError?: (message: string, error: unknown) => void;
}

export interface SkillSourceChangeOptions {
  debounceMs?: number;
  setTimeoutFn?: typeof setTimeout;
  clearTimeoutFn?: typeof clearTimeout;
}

export interface SkillSourceChangeHandler {
  handleChange: () => void;
  dispose: () => void;
}

const DEFAULT_DEBOUNCE_MS = 500;

export function createSkillSourceChangeHandler(
  actions: SkillSourceChangeActions,
  options: SkillSourceChangeOptions = {},
): SkillSourceChangeHandler {
  const setTimer = options.setTimeoutFn ?? setTimeout;
  const clearTimer = options.clearTimeoutFn ?? clearTimeout;
  const debounceMs = options.debounceMs ?? DEFAULT_DEBOUNCE_MS;
  let composeTimer: ReturnType<typeof setTimeout> | undefined;

  const start = (
    label: string,
    action: (() => void | Promise<void>) | undefined,
  ): Promise<void> => {
    if (!action) {
      return Promise.resolve();
    }
    try {
      return Promise.resolve(action())
      .catch(error => actions.reportError?.(label, error));
    } catch (error) {
      actions.reportError?.(label, error);
      return Promise.resolve();
    }
  };

  const run = (label: string, action: (() => void | Promise<void>) | undefined) => {
    void start(label, action);
  };

  const scheduleCompose = () => {
    if (!actions.composeFixture) {
      return;
    }
    if (composeTimer) {
      clearTimer(composeTimer);
    }
    composeTimer = setTimer(() => {
      composeTimer = undefined;
      run("OpenPhysics authoring fixture compose failed", actions.composeFixture);
    }, debounceMs);
  };

  return {
    handleChange: () => {
      // Invalidating synchronously makes the UI reject old diagnostics before
      // any source-triggered fast/catalog work can begin. The coordinator
      // receives independent watcher/SSE requests and is the sole coalescer.
      run("OpenPhysics skill diagnostics invalidation failed", actions.invalidateDiagnostics);
      const fastRefresh = actions.refreshFast ?? actions.refreshWorkshop;
      const diagnosticsSchedule = actions.scheduleDiagnostics ?? actions.refreshProblems;
      const fast = Promise.all([
        start("OpenPhysics Skill Workshop fast refresh failed", fastRefresh),
        start("OpenPhysics authoring catalog refresh failed", actions.refreshCatalog),
      ]);
      void fast.then(() => {
        run("OpenPhysics skill diagnostics refresh failed", diagnosticsSchedule);
      });
      scheduleCompose();
    },
    dispose: () => {
      if (composeTimer) {
        clearTimer(composeTimer);
        composeTimer = undefined;
      }
    },
  };
}
