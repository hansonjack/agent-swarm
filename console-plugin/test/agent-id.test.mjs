import test from "node:test"
import assert from "node:assert/strict"
import { cliAgentId } from "../host/drivers.js"

test("cliAgentId is deterministic per launch and distinct across launches", () => {
  const a = cliAgentId("claude_code", "L-20261121-165417-cdc6e6")
  const b = cliAgentId("claude_code", "L-20261121-165418-cdc6e6")
  assert.match(a, /^A-claude-code-cli-[0-9a-f]{12}$/)
  assert.equal(a, cliAgentId("claude_code", "L-20261121-165417-cdc6e6"))
  assert.notEqual(a, b)
})
