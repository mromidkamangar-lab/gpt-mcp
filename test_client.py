#!/usr/bin/env python3
"""Live smoke test for the GPT MCP server over stdio.

Usage: test_client.py [pool|check|gen-noref|gen-lock]
  pool       -> gpt_pool_status
  check      -> gpt_check_login (first usable account)
  gen-noref  -> text-only infographic, lock_refs=False
  gen-lock   -> seller1 scene 4 via wrapper (no refs) -- same as gen-noref
                path but through gpt_generate_seller1_scene
Spawns the server exactly like Hermes does (env below) and calls tools.
"""
import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

MODE = sys.argv[1] if len(sys.argv) > 1 else "pool"


async def main():
    env = {**os.environ,
           "DISPLAY": ":99",
           "GPT_MCP_HOME": os.environ.get("GPT_MCP_HOME", str(Path(__file__).parent)),
           "GPT_POOL_JSON": os.environ.get("GPT_POOL_JSON", str(Path(__file__).parent / "docs/pool.example.json")),
           "GPT_OUT_DIR": os.environ.get("GPT_OUT_DIR", str(Path(__file__).parent / "out")),
           "GPT_PROFILE_ROOT": os.environ.get("GPT_PROFILE_ROOT", str(Path(__file__).parent / "profiles")),
           "GPT_CHROME_PATH": "/usr/bin/google-chrome",
           "GPT_IMAGE_TIMEOUT_S": "420"}
    params = StdioServerParameters(command="./.venv/bin/python",
                                   args=["server.py"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as sess:
            await sess.initialize()
            tools = await sess.list_tools()
            print("TOOLS:", [t.name for t in tools.tools], flush=True)
            if MODE == "pool":
                r = await sess.call_tool("gpt_pool_status", {})
            elif MODE == "check":
                email = sys.argv[2] if len(sys.argv) > 2 else None
                r = await sess.call_tool("gpt_check_login", {"email": email} if email else {})
            elif MODE == "gen-noref":
                r = await sess.call_tool("gpt_generate_image", {
                    "prompt": ("Minimalist flat infographic on a deep navy background: "
                               "three large glowing amber icons in a row -- a price tag, "
                               "a shopping cart, and a checked clipboard -- with NO text, "
                               "NO letters, NO people, NO logos. Clean vector style."),
                    "lock_refs": False,
                    "output_name": "smoke-noref-infographic.jpg"})
            elif MODE == "gen-lock":
                r = await sess.call_tool("gpt_generate_seller1_scene", {
                    "slug": "answering-customer-questions-digikala-seller-panel",
                    "scene_index": 4,
                    "output_name": "smoke-scene4.jpg"})
            else:
                print(f"unknown mode {MODE}"); return 2
            text = "".join(c.text for c in r.content if hasattr(c, "text"))
            print("RESULT:", text[:1200], flush=True)
            print("isError:", r.isError, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
