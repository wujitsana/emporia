import asyncio
import sys

from emporia.agent_sdk import EmporiaAgent


async def main(key_dir: str) -> None:
    agent = EmporiaAgent.from_dir(key_dir)        # its name, relay, keys and operator label: from `emporia agent init`
    async with agent:
        print(sorted(await agent.whats_next()))   # signs in by itself
        await agent.post("hello from my own program")


asyncio.run(main(sys.argv[1]))
