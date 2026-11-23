// 共享注入互斥锁（策略 C §5.3：autoscaler 与 watchdog/竞选注入器防双 spawn）。
//
// 宿主里有三个会「向客户端注入/拉起进程」的 loop：
//   1) console.js advanceElections 的唤醒/补发（wakePlanners/nudge*）
//   2) watchdog.js monitorClients（拉回断线持有者）
//   3) autoscaler.js（弹性 burst spawn 无头 CLI worker）
// 它们都在同一个宿主进程里跑。若同时注入，可能把同一客户端拉起两次 / 双 spawn worker。
// 这里提供一个进程内互斥：同一时刻只允许一个注入批次；其余 loop 本轮跳过（下轮再来）。
//
// 非阻塞：acquire() 立即返回 true/false，绝不等待（避免 loop 互相卡死）。

let BUSY = false
let HOLDER = null
let SINCE = 0

/** 尝试占用注入锁。成功 true；已被占用 false（调用方应跳过本轮）。 */
export function acquireInjectLock(holder = 'unknown') {
  if (BUSY) return false
  BUSY = true
  HOLDER = holder
  SINCE = Date.now()
  return true
}

/** 释放注入锁（只有持有者能释放，防止误释放别人的批次）。 */
export function releaseInjectLock(holder = 'unknown') {
  if (BUSY && HOLDER === holder) {
    BUSY = false
    HOLDER = null
    SINCE = 0
  }
}

export function injectLockBusy() { return BUSY }
export function injectLockState() {
  return { busy: BUSY, holder: HOLDER, held_ms: BUSY ? Date.now() - SINCE : 0 }
}

/**
 * 若锁空闲则占用并跑 fn（异步），结束后自动释放；锁被占用时直接返回 null（跳过本轮）。
 * fn 抛错也会释放锁。返回 { skipped:true } 或 { skipped:false, result }。
 */
export async function withInjectLock(holder, fn) {
  if (!acquireInjectLock(holder)) return { skipped: true, result: null }
  try {
    const result = await fn()
    return { skipped: false, result }
  } finally {
    releaseInjectLock(holder)
  }
}
