import { describe, expect, it } from "vitest";
import { ApiError, apiGet } from "./client";

const jsonResponse = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("apiGet", () => {
  it("returns parsed JSON on success and hits the versioned base path", async () => {
    let calledWith = "";
    const fake = (async (url: string) => {
      calledWith = url;
      return jsonResponse(200, { status: "ok" });
    }) as unknown as typeof fetch;
    await expect(apiGet("/health", fake)).resolves.toEqual({ status: "ok" });
    expect(calledWith).toBe("/api/v1/health");
  });

  it("maps the backend error envelope to ApiError", async () => {
    const fake = (async () =>
      jsonResponse(404, {
        error: { code: "not_found", message: "Watershed not found", request_id: "abc" },
      })) as unknown as typeof fetch;
    const err = (await apiGet("/x", fake).catch((e: unknown) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(404);
    expect(err.body.code).toBe("not_found");
    expect(err.body.request_id).toBe("abc");
  });

  it("reports network failures as network_error", async () => {
    const fake = (async () => {
      throw new TypeError("Failed to fetch");
    }) as unknown as typeof fetch;
    const err = (await apiGet("/health", fake).catch((e: unknown) => e)) as ApiError;
    expect(err.status).toBe(0);
    expect(err.body.code).toBe("network_error");
  });
});
