// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { useAudioRecorder, pickAudioMimeType } from "../../src/hooks/useAudioRecorder";
import { installMockMediaRecorder, MockMediaRecorder } from "../helpers/mockMediaRecorder";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("useAudioRecorder", () => {
  it("starts recording and transitions idle→recording", async () => {
    const h = installMockMediaRecorder();
    const { result } = renderHook(() => useAudioRecorder());
    expect(result.current.supported).toBe(true);
    await act(async () => {
      await result.current.start();
    });
    expect(result.current.status).toBe("recording");
    h.uninstall();
  });

  it("exposes the stream while recording and clears it on stop, cancel and failure", async () => {
    const h = installMockMediaRecorder();
    const { result } = renderHook(() => useAudioRecorder());
    expect(result.current.stream).toBeNull();
    await act(async () => {
      await result.current.start();
    });
    expect(result.current.stream).not.toBeNull();
    await act(async () => {
      await result.current.stop();
    });
    expect(result.current.stream).toBeNull();
    await act(async () => {
      await result.current.start();
    });
    expect(result.current.stream).not.toBeNull();
    act(() => result.current.cancel());
    expect(result.current.stream).toBeNull();
    await act(async () => {
      await result.current.start();
    });
    act(() => h.last?.triggerError());
    expect(result.current.status).toBe("error");
    expect(result.current.stream).toBeNull();
    h.uninstall();
  });

  it("reports insecureContext from window.isSecureContext", () => {
    const { result, rerender } = renderHook(() => useAudioRecorder());
    expect(result.current.insecureContext).toBe(false); // jsdom: undefined or true
    vi.stubGlobal("isSecureContext", false);
    rerender();
    expect(result.current.insecureContext).toBe(true);
  });

  it("stop returns the assembled Blob and stops tracks", async () => {
    const h = installMockMediaRecorder();
    const { result } = renderHook(() => useAudioRecorder());
    await act(async () => {
      await result.current.start();
    });
    let blob: Blob | null = null;
    await act(async () => {
      blob = await result.current.stop();
    });
    expect(blob).toBeInstanceOf(Blob);
    expect(blob!.size).toBeGreaterThan(0);
    expect(result.current.status).toBe("idle");
    expect(h.trackStops[0]).toHaveBeenCalled();
    h.uninstall();
  });

  it("refuses when no supported mime (preserves QuickCapture behaviour)", async () => {
    const onError = vi.fn();
    const h = installMockMediaRecorder({ supported: false }); // isTypeSupported → false
    const { result } = renderHook(() => useAudioRecorder({ onError }));
    await act(async () => {
      await result.current.start();
    });
    expect(result.current.status).toBe("error");
    expect(result.current.error).toMatch(/not supported/i);
    expect(onError).toHaveBeenCalled();
    h.uninstall();
  });

  it("supported=false when MediaRecorder is absent", () => {
    vi.stubGlobal("MediaRecorder", undefined);
    const { result } = renderHook(() => useAudioRecorder());
    expect(result.current.supported).toBe(false);
  });

  it("permission denied → error, no hot mic", async () => {
    const onError = vi.fn();
    installMockMediaRecorder();
    // Override getUserMedia to reject.
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn(async () => {
          throw new DOMException("denied", "NotAllowedError");
        }),
      },
    });
    const { result } = renderHook(() => useAudioRecorder({ onError }));
    await act(async () => {
      await result.current.start();
    });
    expect(result.current.status).toBe("error");
    expect(onError).toHaveBeenCalled();
  });

  it("wires recorder.onerror → error state", async () => {
    const onError = vi.fn();
    const h = installMockMediaRecorder();
    const { result } = renderHook(() => useAudioRecorder({ onError }));
    await act(async () => {
      await result.current.start();
    });
    await act(async () => {
      (h.last as MockMediaRecorder).triggerError();
    });
    await waitFor(() => expect(result.current.status).toBe("error"));
    expect(onError).toHaveBeenCalled();
    h.uninstall();
  });

  it("double start is a no-op", async () => {
    const h = installMockMediaRecorder();
    const gum = navigator.mediaDevices.getUserMedia as ReturnType<typeof vi.fn>;
    const { result } = renderHook(() => useAudioRecorder());
    await act(async () => {
      await result.current.start();
      await result.current.start();
    });
    expect(gum).toHaveBeenCalledTimes(1);
    h.uninstall();
  });

  it("pickAudioMimeType returns '' when nothing supported", () => {
    installMockMediaRecorder({ supported: false });
    expect(pickAudioMimeType()).toBe("");
  });

  // LUM-977 step 2b — the microphone is released when the permission prompt outlives the page.
  function deferredMic() {
    let resolve!: (s: MediaStream) => void;
    const stops: ReturnType<typeof vi.fn>[] = [];
    const getUserMedia = vi.fn(
      () =>
        new Promise<MediaStream>((r) => {
          resolve = r;
        }),
    );
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia },
    });
    const grant = () => {
      const stop = vi.fn();
      stops.push(stop);
      resolve({ getTracks: () => [{ stop }] } as unknown as MediaStream);
    };
    return { getUserMedia, grant, stops };
  }

  it("M1 unmount before getUserMedia resolves stops every track and creates no recorder", async () => {
    const h = installMockMediaRecorder();
    const mic = deferredMic();
    const { result, unmount } = renderHook(() => useAudioRecorder());
    let started!: Promise<void>;
    act(() => {
      started = result.current.start();
    });
    unmount();
    await act(async () => {
      mic.grant();
      await started;
    });
    expect(mic.stops[0]).toHaveBeenCalled();
    expect(h.last).toBeNull();
    h.uninstall();
  });

  it("M1 cancel() before getUserMedia resolves also releases the tracks and records nothing", async () => {
    const h = installMockMediaRecorder();
    const mic = deferredMic();
    const { result } = renderHook(() => useAudioRecorder());
    let started!: Promise<void>;
    act(() => {
      started = result.current.start();
    });
    act(() => result.current.cancel());
    await act(async () => {
      mic.grant();
      await started;
    });
    expect(mic.stops[0]).toHaveBeenCalled();
    expect(h.last).toBeNull();
    expect(result.current.status).toBe("idle");
    h.uninstall();
  });

  it("M2 a first start answered after a cancel and a second start is stopped; the second records", async () => {
    const h = installMockMediaRecorder();
    const resolvers: Array<(s: MediaStream) => void> = [];
    const stops: ReturnType<typeof vi.fn>[] = [];
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn(
          () =>
            new Promise<MediaStream>((r) => {
              resolvers.push(r);
            }),
        ),
      },
    });
    const stream = () => {
      const stop = vi.fn();
      stops.push(stop);
      return { getTracks: () => [{ stop }] } as unknown as MediaStream;
    };
    const { result } = renderHook(() => useAudioRecorder());
    let first!: Promise<void>;
    let second!: Promise<void>;
    act(() => {
      first = result.current.start();
    });
    act(() => result.current.cancel());
    act(() => {
      second = result.current.start();
    });
    await act(async () => {
      resolvers[1]!(stream());
      await second;
    });
    expect(result.current.status).toBe("recording");
    await act(async () => {
      resolvers[0]!(stream());
      await first;
    });
    // The first start's stream (the second one made) is stopped; the live recording is untouched.
    expect(stops[1]).toHaveBeenCalled();
    expect(stops[0]).not.toHaveBeenCalled();
    expect(result.current.status).toBe("recording");
    h.uninstall();
  });

  it("M3 the recorder runs at 64 kbit/s", async () => {
    const h = installMockMediaRecorder();
    const seen: Array<{ mimeType?: string; audioBitsPerSecond?: number } | undefined> = [];
    vi.stubGlobal(
      "MediaRecorder",
      class extends MockMediaRecorder {
        constructor(s: MediaStream, o?: { mimeType?: string; audioBitsPerSecond?: number }) {
          super(s, o);
          seen.push(o);
        }
      },
    );
    const { result } = renderHook(() => useAudioRecorder());
    await act(async () => {
      await result.current.start();
    });
    expect(seen[0]?.audioBitsPerSecond).toBe(64000);
    h.uninstall();
  });

  it("M4 unmount while recording hands the recording to onAbandoned and stops the tracks", async () => {
    const h = installMockMediaRecorder();
    const onAbandoned = vi.fn();
    const { result, unmount } = renderHook(() => useAudioRecorder({ onAbandoned }));
    await act(async () => {
      await result.current.start();
    });
    unmount();
    expect(onAbandoned).toHaveBeenCalledTimes(1);
    const blob = onAbandoned.mock.calls[0]![0] as Blob;
    expect(blob.size).toBeGreaterThan(0);
    expect(h.trackStops[0]).toHaveBeenCalled();
    h.uninstall();
  });

  it("M4 unmount while idle calls nothing", async () => {
    const onAbandoned = vi.fn();
    const { unmount } = renderHook(() => useAudioRecorder({ onAbandoned }));
    unmount();
    expect(onAbandoned).not.toHaveBeenCalled();
  });
});
