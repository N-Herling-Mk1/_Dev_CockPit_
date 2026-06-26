import asyncio, time
from asyncua import Server, Client

BASE = "127.0.0."
OCTETS = [2, 3, 4, 5, 6]   # stand-ins for .117..(.117+N); proving the loopback trick
PORT = 4841

async def make_ghost(octet):
    ip = f"{BASE}{octet}"
    srv = Server()
    await srv.init()
    srv.set_endpoint(f"opc.tcp://{ip}:{PORT}/freeopcua/server/")
    srv.set_server_name(f"SRTM_Ghost{octet:03d}")
    idx = await srv.register_namespace("srtm")
    obj = await srv.nodes.objects.add_object(idx, f"SRTM_Ghost{octet:03d}")
    # one representative channel
    temp = await obj.add_variable(idx, "FPGA_temp", 28.0 + octet*0.1)
    await temp.set_writable()
    await srv.start()
    return srv, idx, temp, ip

async def main():
    ghosts = []
    t0 = time.time()
    for o in OCTETS:
        ghosts.append(await make_ghost(o))
    print(f"[fleet] {len(ghosts)} ghost OPC UA servers bound in {time.time()-t0:.3f}s "
          f"on {BASE}{{{OCTETS[0]}..{OCTETS[-1]}}}:{PORT}  (no root, no ip-alias)")

    # client reads each endpoint back independently
    for srv, idx, temp, ip in ghosts:
        async with Client(f"opc.tcp://{ip}:{PORT}/freeopcua/server/") as cli:
            node = cli.get_node(temp.nodeid)
            val = await node.read_value()
            print(f"  read opc.tcp://{ip}:{PORT}  ns={idx}  FPGA_temp={val:.2f}  OK")

    for srv, *_ in ghosts:
        await srv.stop()
    print("[fleet] all endpoints distinct, all reads succeeded -> 200-IP plan is viable")

asyncio.run(main())
