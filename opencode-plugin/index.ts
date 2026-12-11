import { Plugin } from "@opencode/plugin"
import { spawn, type ChildProcess } from "node:child_process"
import { closeSync, openSync } from "node:fs"
import net from "node:net"

/**
 * Trinity plugin - the OpenCode face of Trinity.
 *
 * 1. Auto-starts the Trinity proxy when OpenCode launches. Reload races are
 *    handled: a predecessor's cleanup may kill its proxy AFTER this setup
 *    probes, so spawn is delay-verified with a late safety-net re-check.
 * 2. Sends identity headers on every model request - the proxy keys
 *    store containers and metrics by them.
 * 3. Tracks time spent per chat (idle-gap accounting, same pattern as
 *    the usage plugin): seconds land in plugin storage under `session/<id>`.
 *
 * Environment overrides:
 *   TRINITY_PYTHON   path to python.exe
 *   TRINITY_PROXY    path to proxy.py
 */

const PROXY_PORT = 11435
const PYTHON =
  process.env.TRINITY_PYTHON ??
  "C:\\Users\\green\\AppData\\Local\\Programs\\Python\\Python312\\python.exe"
const PROXY_SCRIPT =
  process.env.TRINITY_PROXY ??
  "C:\\Users\\green\\Documents\\Default Project\\Trinity\\proxy.py"
const IDLE_MS = 5 * 60_000 // activity gaps longer than this are not counted
const FLUSH_MS = 15_000

function portOpen(port: number): Promise<boolean> {
  return new Promise((resolve) => {
    const socket = net.connect({ port, host: "127.0.0.1" }, () => {
      socket.destroy()
      resolve(true)
    })
    socket.on("error", () => resolve(false))
    socket.setTimeout(500, () => {
      socket.destroy()
      resolve(false)
    })
  })
}

function dirOf(path: string): string {
  return path.replace(/[\\/][^\\/]+$/, "")
}

const delay = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

export default Plugin.define({
  id: "trinity",
  async setup(ctx) {
    // --- 1. auto-start: OpenCode becomes the launcher ---
    // Watchdog: if the proxy dies mid-session (crash, whatever), the next
    // 60s tick respawns it. Output goes to trinity-proxy.log for diagnosis.
    let disposed = false
    let child: ChildProcess | undefined

    const proxyLog = dirOf(PROXY_SCRIPT) + "\\trinity-proxy.log"
    const trySpawn = async (): Promise<void> => {
      if (disposed) return
      if (child && child.exitCode === null) return // ours is alive
      child = undefined
      if (await portOpen(PROXY_PORT)) return // someone else's proxy is up
      try {
        const logFd = openSync(proxyLog, "a")
        const spawned = spawn(PYTHON, [PROXY_SCRIPT], {
          cwd: dirOf(PROXY_SCRIPT),
          stdio: ["ignore", logFd, logFd],
          // silent mode: never pop a browser tab - the dashboard stays
          // available at localhost:11436 for whenever it's wanted
          env: { ...process.env, PYTHONUNBUFFERED: "1", TRINITY_DASHBOARD_OPEN: "0" },
        })
        closeSync(logFd)
        spawned.on("error", (error) => console.error("[trinity] proxy spawn failed:", error))
        spawned.unref?.()
        await delay(1800)
        if (disposed) {
          spawned.kill()
          return
        }
        if (await portOpen(PROXY_PORT)) {
          child = spawned
          console.log(`[trinity] proxy started on :${PROXY_PORT} (log: ${proxyLog})`)
        } else {
          spawned.kill()
          console.error(`[trinity] proxy did not come up (attempt on :${PROXY_PORT})`)
        }
      } catch (error) {
        console.error("[trinity] proxy spawn failed:", error)
      }
    }

    if (await portOpen(PROXY_PORT)) {
      await delay(1200) // let a dying predecessor finish its cleanup
    }
    await trySpawn()
    // safety net: if cleanup ran AFTER this setup (port went dark late), spawn then
    const net2 = setTimeout(() => void trySpawn(), 4000)
    ;(net2 as unknown as { unref?: () => void }).unref?.()
    // watchdog: dead proxy gets replaced within60s
    const watchdog = setInterval(() => void trySpawn(), 60_000)
    ;(watchdog as unknown as { unref?: () => void }).unref?.()

    // --- 2. identity headers on every model request ---
    const canonical = ctx.location.project?.canonical ?? ctx.location.directory ?? ""
    const project = canonical.split(/[\\/]/).filter(Boolean).pop() || "default"

    const headerRegistrations = [
      await ctx.session.hook("http.request", (event) => {
        event.request.headers.set("x-trinity-session", event.sessionID)
        event.request.headers.set("x-trinity-project", project)
        event.request.headers.set("x-trinity-kind", event.kind)
      }),
      await ctx.session.hook("model.request", (event) => {
        event.headers["x-trinity-model"] = `${event.model.providerID}/${event.model.id}`
      }),
    ]

    // --- 3. time spent per chat (idle-gap accounting) ---
    const last = new Map<string, number>()
    const pending = new Map<string, number>()
    let chain: Promise<void> = Promise.resolve()

    const note = (sessionID: string) => {
      const now = Date.now()
      const previous = last.get(sessionID)
      last.set(sessionID, now)
      if (previous === undefined) return
      const gap = now - previous
      if (gap <= 0 || gap > IDLE_MS) return
      pending.set(sessionID, (pending.get(sessionID) ?? 0) + gap / 1000)
    }

    const flush = (): Promise<void> => {
      if (pending.size === 0) return chain
      const entries = [...pending]
      pending.clear()
      chain = chain
        .then(async () => {
          for (const [sessionID, seconds] of entries) {
            const key = `session/${sessionID}`
            const stored = await ctx.storage.get(key)
            const base = typeof stored === "number" ? stored : 0
            await ctx.storage.set(key, Math.round((base + seconds) * 10) / 10)
          }
        })
        .catch((error) => console.error("[trinity] time flush failed:", error))
      return chain
    }

    const timeRegistrations = [
      await ctx.session.hook("prompt", (event) => note(event.sessionID)),
      await ctx.session.hook("context", (event) => note(event.sessionID)),
    ]

    const timer = setInterval(() => void flush(), FLUSH_MS)
    ;(timer as unknown as { unref?: () => void }).unref?.()

    // --- cleanup: flush, dispose hooks, stop only the proxy WE started ---
    return async () => {
      disposed = true
      clearTimeout(net2)
      clearInterval(watchdog)
      clearInterval(timer)
      for (const registration of [...headerRegistrations, ...timeRegistrations]) {
        await registration.dispose()
      }
      for (const sessionID of [...last.keys()]) note(sessionID) // credit the final stretch
      await flush()
      if (child) {
        child.kill()
        console.log("[trinity] proxy stopped")
      }
    }
  },
})
