import { describe, expect, it } from "vitest";
import { applyResult, type Draft, editDraft, makeOp, resolveConflict } from "./sync";

const base: Draft = {
  id: "s1", projectId: "p", candidateSiteId: "c", candidateCode: "CD-0001", assignmentId: null,
  surveyorId: "u1", capturedAt: "2026-12-20T00:00:00Z", data: {}, serverRevision: 0, dirty: [],
  status: "draft", updatedAt: "",
};

describe("offline field sync", () => {
  it("sends every section on create and only changed sections afterwards", () => {
    let d = editDraft(base, "gps", { lat: 8.2 });
    d = editDraft(d, "soil", { hsg: "C" });
    const op = makeOp(d);
    expect(op.base_revision).toBe(0);
    expect(op.changed_sections.sort()).toEqual(["gps", "soil"]);
    d = applyResult(d, { op_id: op.op_id, submission_id: "s1", result: "created", revision: 1 }, op);
    expect(d.status).toBe("synced");
    expect(d.dirty).toEqual([]);
    d = editDraft(d, "stream", { flow_status: "dry" });
    const op2 = makeOp(d);
    expect(op2.changed_sections).toEqual(["stream"]);
    expect(op2.base_revision).toBe(1);
    expect(Object.keys(op2.data)).toEqual(["stream"]);
  });

  it("keeps edits made while a sync was in flight", () => {
    let d = editDraft({ ...base, serverRevision: 1 }, "soil", { hsg: "B" });
    const op = makeOp(d);
    d = editDraft(d, "notes", "late note");
    d = applyResult(d, { op_id: op.op_id, submission_id: "s1", result: "merged", revision: 3 }, op);
    expect(d.dirty).toEqual(["notes"]);
    expect(d.status).toBe("draft");
    expect(d.serverRevision).toBe(3);
  });

  it("records conflicts and resolves them either way", () => {
    let d = editDraft({ ...base, serverRevision: 1 }, "soil", { hsg: "B" });
    const op = makeOp(d);
    d = applyResult(d, { op_id: op.op_id, submission_id: "s1", result: "conflict", conflicting_sections: ["soil"],
      server_revision: 3, server_data: { soil: { hsg: "D" } } }, op);
    expect(d.status).toBe("conflict");
    const mine = resolveConflict(d, "mine");
    expect(mine.serverRevision).toBe(3);
    expect(mine.dirty).toEqual(["soil"]);
    expect(makeOp(mine).base_revision).toBe(3);
    const theirs = resolveConflict(d, "server");
    expect(theirs.data.soil).toEqual({ hsg: "D" });
    expect(theirs.dirty).toEqual([]);
  });

  it("marks rejected operations with the server's reason", () => {
    const d = editDraft(base, "gps", { lat: 1 });
    const op = makeOp(d);
    const r = applyResult(d, { op_id: op.op_id, submission_id: "s1", result: "rejected", error: "GPS" }, op);
    expect(r.status).toBe("rejected");
    expect(r.error).toBe("GPS");
  });
});
