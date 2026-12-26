// What long conversations need from the hooks of the legacy engine (1.18). Only that engine loads this.
export const LumenLongRuns = async () => {
  const systems = new Map();
  return {
    // A caller's prompt carries its system text.
    "chat.message": async (input, output) => {
      systems.set(input.sessionID, output.message.system);
    },
    // After compacting, the engine goes on under a message of its own without one: each step there gets the text
    // of the session's prompt, as the engine itself does when it repeats a prompt.
    "experimental.chat.messages.transform": async (_input, output) => {
      const last = output.messages.findLast((m) => m.info.role === "user");
      if (last?.parts.some((p) => p.metadata?.compaction_continue)) last.info.system = systems.get(last.info.sessionID);
    },
    // Without a context size the engine never compacts by itself.
    // one assumed size; `limit.context` in the engine's configuration states a model's own.
    "chat.params": async (input) => {
      const limit = input.model.limit;
      if (limit && !limit.context) limit.context = 128000;
    },
  };
};
