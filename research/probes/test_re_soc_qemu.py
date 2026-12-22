"""Regression tests for the MC892 offline evidence and disposable QEMU fixture."""
import base64
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import s1_soc_re as re_soc
from qemu import mk_mc892_flash as flash
from qemu.observe_mc892_boot import RSP


def board_executable():
    if configured := os.environ.get('MC892_BOARD_QEMU'):
        return configured
    # Detached worktrees share the project toolchain and private QEMU build.
    for root in (re_soc.ROOT.parent, Path(re_soc.PYTHON).parents[2]):
        binary = root / 'build/mc892-qemu/obj/qemu-system-arm'
        if binary.is_file():
            return str(binary)


class Synthetic(unittest.TestCase):
    def test_interleaved_quarters(self):
        data = b''.join(bytes([i])*512 for i in range(4))
        spare = b'\xc9\xff\x92\x00\xff\x02\x03\xff'
        raw = flash.encode_page(data,spare)
        self.assertEqual(len(raw),2112)
        self.assertEqual(flash.page_parts(raw),(data,spare))
        for i,(begin,end) in enumerate(((0,534),(534,1060),(1060,1586),(1586,2112))):
            self.assertEqual(raw[begin:begin+512],bytes([i])*512)
            offset = begin+512+(8 if i==0 else 0)
            self.assertEqual(raw[offset:end],b'\xff'*(end-offset))

    def test_short_page_and_invalid_sizes(self):
        d,s = flash.page_parts(flash.encode_page(b'A',b'\x59'))
        self.assertEqual(d,b'A'+b'\xff'*2047)
        self.assertEqual(s,b'\x59'+b'\xff'*7)
        for data,spare in ((bytes(2049),b''),(b'',bytes(9))):
            with self.assertRaises(ValueError): flash.encode_page(data,spare)
        with self.assertRaises(ValueError): flash.page_parts(bytes(2111))
        with self.assertRaises(ValueError): next(flash.pages({},{}))

    def test_independent_shim_preimages(self):
        fixture = bytearray(0x4000)
        for n,off,before,after in flash.SHIMS.values(): fixture[off:off+len(before)]=before
        original = {'loader2':bytes(fixture)}
        for choice,(n,off,before,after) in flash.SHIMS.items():
            output = flash.with_shims(original,[choice])[n]
            self.assertEqual(output,original[n][:off]+after+original[n][off+len(before):])
            self.assertEqual(original[n][off:off+len(before)],before)
            with self.assertRaisesRegex(ValueError,'stock instruction'):
                flash.with_shims({n:output},[choice])

    def test_no_overwrite_or_partial_publication(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            target = directory/'original'
            target.write_bytes(b'keep')
            link = directory/'link'
            link.symlink_to(target)
            for path in (target,link):
                with self.assertRaises(FileExistsError): flash.build(path)
            bad = directory/'incomplete.img'
            with patch.object(flash,'stock',return_value=({},{})):
                with self.assertRaises(ValueError): flash.build(bad)
            self.assertEqual(sorted(p.name for p in directory.iterdir()),['link','original'])
            self.assertEqual(target.read_bytes(),b'keep')

    def test_timeout_rejected_before_launch(self):
        for timeout in (0,-1,float('nan'),float('inf')):
            with self.assertRaises(ValueError): re_soc.verify({},timeout=timeout)


class Retail(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parts,cls.rows = re_soc.stock()
        cls.temp = tempfile.TemporaryDirectory(prefix='mc892-test-')
        cls.addClassCleanup(cls.temp.cleanup)
        cls.image = Path(cls.temp.name)/'fixture.img'
        flash.build(cls.image)
        cls.registry = json.loads(re_soc.REGISTRY.read_text())

    def test_whole_image_and_all_component_digests(self):
        self.assertEqual(len(self.parts),53)
        self.assertEqual(self.image.stat().st_size,132*1024*1024)
        with self.image.open('rb') as image:
            self.assertEqual(hashlib.file_digest(image,'sha256').hexdigest(),
                             self.registry['nand']['stock_image_sha256'])
        boot = {'loader1':0,'loader2':8,'loader3':27}
        with self.image.open('rb') as f:
            for name,row in self.rows.items():
                at = boot.get(name,row['p14']//2048)
                f.seek(at*2112)
                digest = hashlib.sha256()
                for offset in range(0,row['bytes'],2048):
                    raw = f.read(2112)
                    chunk = raw[:512]+raw[534:1046]+raw[1060:1572]+raw[1586:2098]
                    digest.update(chunk[:min(row['bytes']-offset,2048)])
                self.assertEqual(digest.hexdigest(),row['sha256'],name)
            for page in (2,4,6):
                f.seek(page*2112)
                self.assertEqual(b''.join(flash.page_parts(f.read(2112))[0] for _ in range(2)),
                                 self.parts['loader1'])

    def test_marker_and_logical_block_on_every_page(self):
        resource = self.rows['storage']['p14']//flash.BLOCK
        end = 4 + len(self.parts['program'])//flash.BLOCK
        self.assertEqual((end,resource),(117,146))
        resource_blocks = {block for name,row in self.rows.items() if row['p14']>=resource*flash.BLOCK
                           for block in range(row['p14']//flash.BLOCK,
                               (row['p14']+row['bytes']+flash.BLOCK-1)//flash.BLOCK)}
        with self.image.open('rb') as f:
            for pg in range(65536):
                physical = f.read(2112)
                b,i = divmod(pg,64)
                spare = b'\xff'*8
                if pg < 128:
                    spare = bytes.fromhex('c9ff4000000203ff' if pg<8 else 'c9ff9200ff0203ff')
                elif b in (2,3) and i == 0:
                    spare = bytes([0xbb,255,5-b,0,0,255,255,255])
                    self.assertEqual(physical[:4],b'\x00\x03\xff\xff')
                elif 4 <= b < end:
                    spare = b'\x59\xff'+struct.pack('>H',b-4)+b'\xff'*4
                elif b in resource_blocks:
                    spare = b'\xdd\xff'+struct.pack('>H',b-146)+b'\xff'*4
                else:
                    self.assertEqual(physical,b'\xff'*2112,pg)
                self.assertEqual(physical[512:520],spare,pg)
            self.assertEqual(f.read(1),b'')

    def test_shims_change_only_named_instruction_bytes(self):
        patched = Path(self.temp.name)/'shim.img'
        flash.build(patched,shims=tuple(flash.SHIMS))
        changes = {}
        for n,off,before,after in flash.SHIMS.values():
            pg,col = divmod(off,2048)
            quarter,byte = divmod(col,512)
            at = (8+pg)*2112+(0,534,1060,1586)[quarter]+byte
            self.assertEqual(self.parts[n][off:off+len(before)],before)
            changes[at]=(before,after)
        with self.image.open('rb') as stock, patched.open('rb') as other:
            cursor = 0
            for at,(old,new) in sorted(changes.items()):
                self.assertEqual(stock.read(at-cursor),other.read(at-cursor))
                self.assertEqual(stock.read(len(old)),old)
                self.assertEqual(other.read(len(new)),new)
                cursor = at+len(old)
            while True:
                chunk = stock.read(1024*1024)
                self.assertEqual(chunk,other.read(1024*1024))
                if not chunk: break

    def test_linux_machine_tables_and_modules(self):
        linux=re_soc.linux_evidence(self.parts)
        self.assertEqual((linux['bytes'],linux['symbol_count'],linux['compatible']),
                         (5187520,31120,'panasonic,pvc03v'))
        self.assertEqual(linux,self.registry['linux'])
        self.assertEqual(linux['memory'],[[0x82000000,32<<20],[0x1f0000000,128<<20]])
        self.assertEqual(linux['modules']['cpu_iccdrv']['ioremap_ranges'],
                         [[0x80001000,0x1000],[0x70000000,0x20000]])
        self.assertEqual(linux['modules']['cpu_icsmdrv']['ioremap_ranges'],[[0x80002000,0x2000]])
        self.assertEqual(linux['uart_named_symbols'],[])
        self.assertEqual([linux['rootfs'][n]['bytes_used'] for n in ('rootfs1','rootfs2')],
                         [2950869,9775976])
        icc = linux['modules']['cpu_iccdrv']['init_call_relocations']
        self.assertEqual((icc['0x138'],icc['0x1f4']),('__arm_ioremap','request_threaded_irq'))
        self.assertEqual(linux['modules']['cpu_icsmdrv']['init_call_relocations']['0xe0'],
                         '__arm_ioremap')
        image=bytearray(re_soc.unpack_kernel(self.parts['zimage']))
        image[0x414850] ^= 1
        with self.assertRaisesRegex(ValueError,'markers'): re_soc.symbols(image)
        table=re_soc.program_tables(self.parts['program'])
        self.assertEqual(table,self.registry['program_tables'])
        for i,t in enumerate(table['timers']):
            self.assertEqual((t['base'],t['rtos_id'],t['intid']),
                             (0x7f020000+0x1000*(i//2)+0x20*(i%2),0x58+i,36+i))

    def test_registry_anchors_and_trace(self):
        self.assertEqual(re_soc.check_registry(self.parts),len(self.registry['anchors']))
        src = dict(self.parts)
        first = self.registry['anchors'][0]; n = first['component']; off=int(first['address'],16)
        corrupt = bytearray(src[n]); corrupt[off] ^= 1; src[n]=corrupt
        with self.assertRaisesRegex(ValueError,'source evidence mismatch'): re_soc.check_registry(src)
        rows=self.registry['cold_trace_rows']
        tsv='kind\tstage\tcpu\tpc\ttarget_or_pa\tbytes\tcount\tencoding\tassembly\n'+''.join(
            '\t'.join(map(str,r))+'\n' for r in rows)
        self.assertEqual(hashlib.sha256(tsv.encode()).hexdigest(),self.registry['cold_trace']['tsv_sha256'])
        self.assertEqual(len(rows),6212)
        self.assertEqual(Counter(r[0] for r in rows),{'B':3224,'R':628,'W':2360})
        self.assertEqual(self.registry['cold_trace']['row_count'],len(rows))
        prior=self.registry['cold_trace']['previous_capture']
        old_counts=dict(prior['changed_counts_by_zero_based_row'])
        # 新的采集只在末尾追加行；重建上一版 TSV 时按当时行数切片，
        # 这样历史行的零基索引与计数替换仍然成立。
        historical=[r[:6]+[old_counts.get(i,r[6])] for i,r in enumerate(rows[:prior['rows']])]
        old_tsv='\t'.join(re_soc.TRACE_HEADER.split('\t')[:7])+'\n'+''.join(
            '\t'.join(map(str,r))+'\n' for r in historical)
        self.assertEqual(hashlib.sha256(old_tsv.encode()).hexdigest(),prior['sha256'])
        self.assertEqual({r[1] for r in rows},{1,2,3})
        writes={(r[3],r[4]):r[6] for r in rows if r[0]=='W'}
        self.assertEqual(writes[('0x64fa','0x7f000d04')],len(self.parts['program'])//512)
        self.assertIn(('0x394','0x80008000'),writes)

    def test_three_real_slices_qemu_11(self):
        result=re_soc.verify(self.parts)
        self.assertIn('11.1.3',result['version'])
        self.assertEqual(result,self.registry['results']['slices'])
        self.assertEqual([v['status'] for v in result['scenarios'].values()],['QEMU_VERIFIED']*3)

    def board_binary(self):
        qemu = board_executable()
        self.assertTrue(qemu,'set MC892_BOARD_QEMU to the output of qemu/build_qemu_mc892.sh')
        return qemu

    def test_qemu_82_cold_dma(self):
        qemu=self.board_binary()
        trace=Path(self.temp.name)/'audit.tsv'
        cold=re_soc.board_run(qemu,self.parts,self.image,60,audit=trace)
        self.assertEqual(cold['version'],{'major':8,'minor':2,'micro':2})
        self.assertEqual(cold['executed']['0x130004'],[0,1,2])
        self.assertIn(3,cold['executed']['0x370'])
        self.assertEqual(cold['evidence']['sha256'],self.rows['program']['sha256'])
        self.assertEqual(cold['evidence'],self.registry['results']['cold']['evidence'])
        data=trace.read_text()
        self.assertIn('W\t3\t0\t0x64fa\t0x7f000d04\t4\t28928\t',data)
        self.assertIn('W\t3\t3\t0x394\t0x80008000\t4\t1\t',data)
        # The accepted path fixes the sector count. Poll counts depend on scheduling.
        rows=[line.split('\t') for line in data.splitlines()[1:]]
        expected = {tuple(map(str,r[:6]+r[7:])) for r in self.registry['cold_trace_rows']}
        # 保留旧平面 I²C 窗口的完整基线，按新控制器实测差集逐行替换。
        delta = (re_soc.ROOT/'registry/mc892_loader3_i2c_delta.tsv').read_text().splitlines()[1:]
        for line in delta:
            change, *fields = line.split('\t')
            key = tuple(fields)
            self.assertEqual(key[1:3], ('3', '0'))
            pc = int(key[3], 16)
            encoded = bytes.fromhex(key[6])
            self.assertEqual(encoded, self.parts['loader3'][pc:pc+len(encoded)])
            if change == '-':
                expected.remove(key)
            else:
                self.assertEqual(change, '+')
                self.assertNotIn(key, expected)
                expected.add(key)
        actual = {tuple(r[:6]+r[7:]) for r in rows}
        self.assertEqual(len(rows),len(actual))
        self.assertTrue(actual==expected,
                        f'MMIO/branch site delta: {len(expected-actual)} missing, {len(actual-expected)} new')
        self.assertEqual(sum(int(r[6]) for r in rows if r[:5]==['W','3','0','0x64fa','0x7f000d04']),
                         28928)

    def test_apu0_layout_matches_arm_consumer(self):
        # 静态交叉核对。只解析发布段，不把它接到复位处理或任何来宾读操作。
        raw = struct.unpack('<32768H', self.parts['apu0_code_i'])
        code = [raw[i ^ 3] for i in range(len(raw))]
        regs, stores = {}, {}
        pc = 0x3f24
        while pc < 0x3f71:
            op = code[pc]
            if op in (0xa4e0, 0xa4e1):
                regs[op & 1] = code[pc+1]
                pc += 2
            elif code[pc:pc+2] == [0xed83, 0x9380]:
                regs[0] = code[pc+2]
                pc += 3
            else:
                self.assertEqual(op, 0xd7e6)
                self.assertIn(code[pc+1], (0xdb00, 0xdb01))
                self.assertEqual(code[pc+2], 0)
                stores[code[pc+3]] = regs[code[pc+1] & 1]
                pc += 4
        self.assertEqual(code[pc:pc+4], [0xd7e6, 0xd300, 0, 0x204])
        self.assertEqual(stores[0x200], 0x2100)
        self.assertEqual(code[0x3fb3:0x3fb9], [0xd7e6, 0x7308, 0, 0x56c, 0xc26e, 0x6588])
        base = code[0x3fb6]
        offsets = [stores[base+i] for i in range(0, 12, 2)]
        self.assertEqual(offsets, [0x148, 0x31f0, 0x40d0, 0x4358, 0x450c, 0x5f90])
        self.assertEqual([stores[base+off//2] for off in offsets],
                         [0x1234, 0x5678, 0x9012, 0x3456, 0x7890, 0x5678])

    def test_qemu_82_nand_apu0_load(self):
        # 在来宾释放 APU0 之前停住；即便以后实现了握手，本用例仍取同一时刻。
        args = [self.board_binary(), '-M', 'mc892', '-smp', '4', '-accel', 'tcg,thread=single',
                '-S', '-bios', str(self.image), '-nodefaults', '-display', 'none',
                '-monitor', 'none', '-serial', 'none', '-gdb', 'stdio']
        host, guest = socket.socketpair()
        with host, guest, subprocess.Popen(args, stdin=guest, stdout=guest) as process:
            try:
                guest.close()
                host.settimeout(60)
                rsp = RSP(host)
                rsp.call('?')
                rsp.ok('Hc-1')
                rsp.ok('Z1,296400,2')
                packet = rsp.call('c')
                self.assertRegex(packet, r'^T05.*thread:0*1;')
                regs = rsp.regs('1')
                self.assertEqual((regs[15], regs[1]), (0x296400, 0x7c14071c))
                self.assertTrue(int.from_bytes(rsp.memory(regs[1], 4), 'little') & 8)
                self.assertFalse(regs[0] & 8)
                for addr, name in ((0x7b020000, 'apu0_code_i'), (0x7b000000, 'apu0_data_i')):
                    digest = hashlib.sha256()
                    for off in range(0, 65536, 1024):
                        digest.update(rsp.memory(addr+off, 1024))
                    self.assertEqual(digest.digest(), hashlib.sha256(self.parts[name][:65536]).digest(), name)
            finally:
                process.kill()

    def test_qemu_82_dram_sleep_readback(self):
        result=re_soc.board_run(self.board_binary(),self.parts,self.image,60,power_off=True)
        self.assertEqual(result['mode'],'nand-power-off')
        for address in ('0x384ae4','0x384c76','0x70028038'):
            self.assertIn(0,result['executed'][address])
        self.assertEqual(result['evidence']['dram_sleep'],
                         {'bytes':6144,'sram':'0x70028000','sha256':self.rows['dram_sleep']['sha256']})
        self.assertEqual(result['evidence'],self.registry['results']['dram_sleep']['evidence'])

    def test_qemu_82_preloaded_cpu3_linux(self):
        direct=re_soc.board_run(self.board_binary(),self.parts,timeout=45)
        for address in ('0x80000000','0x83c00000','0x82008000','0xc0499898',
                        '0xc049fa60','0xc049a054','0xc0008788'):
            self.assertEqual(direct['executed'][address],[3])
        self.assertEqual(direct,self.registry['results']['linux_preloaded'])
        self.assertIn('readonly on device 31:0',direct['evidence']['printk'])

    def test_delivery_contains_no_key_material(self):
        key = re_soc.upd.read_key(re_soc.hle.KEY_FILE)
        forms=(key,key.hex().encode(),key.hex().upper().encode(),base64.b64encode(key),
               base64.urlsafe_b64encode(key),key.hex(':').encode(),key.hex(' ').encode())
        for file in ('research/probes/s1_soc_re.py','research/probes/test_re_soc_qemu.py','registry/mc892_hw_map.json',
                     'qemu/mk_mc892_flash.py','qemu/mc892_board.c','qemu/build_qemu_mc892.sh',
                     'qemu/mc892_apu0.c','qemu/mc892_apu0.h',
                     'docs/re-mc892-soc-qemu-bringup.md','docs/re-mc892-e2e-coldboot.md',
                     'docs/re-mc892-qtest.md','docs/re-mc892-boot-observer.md',
                     'docs/re-mc892-apu-startup.md','docs/re-mc892-linux-start-task.md',
                     'registry/mc892_loader3_i2c_delta.tsv','qemu/observe_mc892_boot.py',
                     'qemu/test_boot_observer.py','HANDOVER.md'):
            content=(re_soc.ROOT/file).read_bytes()
            self.assertFalse(any(pattern in content for pattern in forms),file)


class QemuPeripherals(unittest.TestCase):
    """独立 qtest 运行已建模 MMIO 外设；这些结果不计入 S1–S4。"""

    @classmethod
    def setUpClass(cls):
        cls.qemu = board_executable()
        if not cls.qemu:
            raise unittest.SkipTest('set MC892_BOARD_QEMU to the MC892 board QEMU binary')

    def qtest_machine(self, battery_adc=None, trace_apu=False, arm_fixture=None):
        """默认只测 MMIO。四核指令夹具用 TCG 执行，通过 qtest 读取结果 RAM。"""
        temp = tempfile.TemporaryDirectory(prefix='mc892-qtest-')
        socket_path = str(Path(temp.name)/'qtest.sock')
        machine = 'mc892'
        if battery_adc is not None:
            machine += f',battery-adc={battery_adc}'
        process = None
        client = None
        reader = None
        cleaned = False
        irq_events = []

        def cleanup():
            nonlocal cleaned
            if cleaned:
                return
            cleaned = True
            try:
                if reader is not None:
                    try:
                        reader.close()
                    except OSError:
                        pass
                if client is not None:
                    try:
                        client.close()
                    except OSError:
                        pass
            finally:
                try:
                    if process is not None and process.poll() is None:
                        try:
                            process.terminate()
                        except ProcessLookupError:
                            pass
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            try:
                                process.kill()
                            except ProcessLookupError:
                                pass
                            process.wait()
                finally:
                    temp.cleanup()

        self.addCleanup(cleanup)
        trace = Path(temp.name)/'apu.trace'
        diagnostic = Path(temp.name)/'apu.stderr'
        extra = ['-d', 'exec', '-D', str(trace)] if trace_apu else []
        accel = 'qtest'
        if arm_fixture is not None:
            source = Path(temp.name) / 'fixture.S'
            object_file = source.with_suffix('.o')
            binary = source.with_suffix('.bin')
            source.write_text('.syntax unified\n.cpu cortex-a7\n.arm\n' + arm_fixture)
            subprocess.run(['arm-none-eabi-as', '-o', object_file, source], check=True)
            subprocess.run(['arm-none-eabi-objcopy', '-O', 'binary', object_file, binary], check=True)
            accel = 'tcg,thread=single'
            extra.extend(['-device', f'loader,file={binary},addr=0x60000,force-raw=on'])
            for cpu in range(4):
                extra.extend(['-device', f'loader,addr=0x60000,cpu-num={cpu}'])
        errors = diagnostic.open('wb') if trace_apu else None
        if errors:
            self.addCleanup(errors.close)
        process = subprocess.Popen(
            [self.qemu, '-M', machine, '-nodefaults', '-display', 'none',
             '-accel', accel, '-qtest', f'unix:path={socket_path},server=on,wait=off',
             '-qtest-log', os.devnull, *extra],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors or subprocess.DEVNULL,
        )

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if process.poll() is not None:
                self.fail(f'MC892 qtest QEMU exited during startup (status {process.returncode})')
            candidate = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                candidate.connect(socket_path)
                client = candidate
                break
            except (FileNotFoundError, ConnectionRefusedError):
                candidate.close()
                time.sleep(0.05)
        else:
            self.fail('timed out waiting for the MC892 qtest socket')

        client.settimeout(5)
        reader = client.makefile('rb')

        def response():
            while True:
                raw = reader.readline()
                if not raw:
                    self.fail('MC892 qtest socket closed before a reply')
                line = raw.decode('ascii').strip()
                if line.startswith('IRQ '):
                    fields = line.split()
                    self.assertEqual(len(fields), 3, f'malformed qtest IRQ event: {line!r}')
                    irq_events.append((fields[1], int(fields[2], 0)))
                    continue
                return line

        def command(text):
            client.sendall((text+'\n').encode('ascii'))
            reply = response()
            self.assertTrue(reply == 'OK' or reply.startswith('OK '),
                            f'qtest command {text[:64]!r} failed: {reply!r}')
            if reply == 'OK':
                return None
            return int(reply.split()[1], 0)

        def read(address, width):
            suffix = {1: 'b', 2: 'w', 4: 'l'}[width]
            return command(f'read{suffix} 0x{address:x}')

        def write(address, value, width):
            suffix = {1: 'b', 2: 'w', 4: 'l'}[width]
            command(f'write{suffix} 0x{address:x} 0x{value:x}')

        def take_irqs():
            events = list(irq_events)
            irq_events.clear()
            return events

        return {
            'read8': lambda address: read(address, 1),
            'read16': lambda address: read(address, 2),
            'read32': lambda address: read(address, 4),
            'write8': lambda address, value: write(address, value, 1),
            'write16': lambda address, value: write(address, value, 2),
            'write32': lambda address, value: write(address, value, 4),
            'load': lambda address, data: command(
                f'b64write {address:#x} {len(data)} {base64.b64encode(data).decode("ascii")}'),
            'trace': trace.read_text,
            'diagnostic': diagnostic.read_text,
            'clock_step': lambda ns: command(f'clock_step {ns}'),
            'intercept_gic': lambda: command('irq_intercept_in /machine/unattached/device[3]'),
            'take_irqs': take_irqs,
            'stop': cleanup,
        }

    def check_apu_handshake(self, pointer, expected, patch_word=None, zero=False):
        parts, _ = re_soc.stock(('apu0_code_i', 'apu0_data_i'))
        code = bytearray(parts['apu0_code_i'])
        data = parts['apu0_data_i'][:65536]
        self.assertEqual(hashlib.sha256(code).hexdigest(),
                         '14320a9f0d89a641788055d6bdbdc2a944561f96219ba02fa6e6b9cb99a6ea99')
        self.assertEqual(hashlib.sha256(data).hexdigest(),
                         'ac51f983017ab1d561ddfd11f7a03bd74d16ab81f0efdbcd67c9530976d708f4')
        if zero:
            code = bytes(len(code))
        if patch_word is not None:
            pc, original, replacement = patch_word
            at = 2 * (pc ^ 3)
            self.assertEqual(struct.unpack_from('<H', code, at)[0], original)
            struct.pack_into('<H', code, at, replacement)

        q = self.qtest_machine(trace_apu=True)
        ram, ctrl = 0x7b000000, 0x7c14071c
        read, write, advance = q['read32'], q['write32'], q['clock_step']
        q['load'](0x7b020000, code)
        q['load'](ram, data)
        write(ctrl, 0x1f)
        q['write8'](ctrl + 1, 0x80)
        advance(1_000_000)
        self.assertEqual((read(ctrl), read(ram + 0x400)), (0x801f, 0))
        q['write8'](ctrl, 0x17)
        self.assertEqual(read(ram + 0x400), 0)  # MMIO only schedules execution
        advance(1_000_000)
        first = read(ram + 0x400)
        self.assertEqual((first, read(ram + 0x404)), (expected[0], 0), q['diagnostic']())
        if first:
            self.assertIn('APU0 WAIT', q['trace']())
            self.assertEqual(read(ram + 0x408), 0)
            write(ram + 0x408, pointer)
            advance(1_000_000)
        self.assertEqual((read(ram + 0x400), read(ram + 0x404)), expected, q['diagnostic']())
        trace = q['trace']()
        if zero:
            self.assertNotIn('APU0 STORE', trace)
            self.assertNotIn('BUS_W', trace)
            self.assertRegex(q['diagnostic'](), r'pc=8000 retired=32768 writes=0 .*fetch outside')
        else:
            table = read(pointer + 0x58)
            self.assertEqual((table, q['read16'](pointer + 0x6c)), (0x056c, 0x1234))
            base = ram + 2 * table
            offsets = tuple(read(base + 4 * k) for k in range(6))
            self.assertEqual(offsets, (0x148, 0x31f0, 0x40d0, 0x4358, 0x450c, 0x5f90))
            self.assertEqual(tuple(read(base + offset) for offset in offsets),
                             (0x1234, 0x5678, 0x9012, 0x3456, 0x7890, 0x5678))
            self.assertRegex(trace, rf'pc=3f28 .*off=0400 size=4 value={first:08x}')
            self.assertRegex(trace, rf'pc=4064 .*off=0404 size=4 value={expected[1]:08x}')
            self.assertRegex(trace, r'APU0 WAIT [^\n]*pc=3eb3 back=3ed6 retired=\d+ '
                                    r'writes=\d+ kind=runtime')
        write(ctrl, read(ctrl))
        advance(1_000_000)
        self.assertEqual(q['diagnostic']().count('APU0 HALT'), int(zero))
        self.assertEqual(q['trace']().count('kind=runtime'), trace.count('kind=runtime'))
        self.assertEqual(q['trace']().count('APU0 STORE'), trace.count('APU0 STORE'))
        return trace

    def test_qtest_apu0_retail_a000(self):
        self.check_apu_handshake(0x7b00a000, (0x2100, 1))

    def test_qtest_apu0_retail_b000(self):
        self.check_apu_handshake(0x7b00b000, (0x2100, 1))

    def test_qtest_apu0_zero_code(self):
        self.check_apu_handshake(None, (0, 0), zero=True)

    def test_qtest_apu0_wrong_first_immediate(self):
        self.check_apu_handshake(0x7b00a000, (0x2101, 1), (0x3f25, 0x2100, 0x2101))

    def test_qtest_apu0_wrong_first_register(self):
        self.check_apu_handshake(0x7b00a000, (0x5678, 1), (0x3f29, 0xdb00, 0xdb01))

    def test_qtest_apu0_wrong_second_immediate(self):
        self.check_apu_handshake(0x7b00a000, (0x2100, 0), (0x4063, 0x4301, 0x4300))

    def load_apu_program(self, q, words):
        raw = bytearray(8 * ((len(words) + 3) // 4))
        for pc, word in enumerate(words):
            struct.pack_into('<H', raw, 2 * (pc ^ 3), word)
        q['load'](0x7b020000, raw)

    def test_apu_reset_wait_and_code_visibility(self):
        q = self.qtest_machine(trace_apu=True)
        data, code, ctrl = 0x7b000000, 0x7b020000, 0x7c14071c
        # Read host pointer, branch back if zero, store the value and halt.
        words = [0xd7e6, 0xd300, 0, 0x204, 0x4a60, 0xd7ee, 0x1020, 0xffff, 0xfff7,
                 0xd7e6, 0xdb00, 0, 0x80, 0xffff]
        self.load_apu_program(q, words)
        write, advance = q['write32'], q['clock_step']
        write(ctrl, 8)
        write(ctrl, 0)
        write(ctrl, 8)  # cancel the scheduled first generation
        advance(1000)
        self.assertNotIn('WAIT', q['trace']())
        write(ctrl, 0)
        advance(1000)
        self.assertEqual(q['trace']().count('APU0 WAIT'), 1)
        write(data + 0x100, 0xdeadbeef)
        q['write8'](data + 0x40a, 0)
        advance(1000)
        self.assertEqual(q['trace']().count('APU0 WAIT'), 2)
        self.assertEqual(q['read32'](data + 0x100), 0xdeadbeef)
        q['write16'](code + 2 * (4 ^ 3), 0x4a70)
        advance(1000)
        self.assertEqual(q['read32'](data + 0x100), 0)
        self.assertEqual(q['diagnostic']().count('APU0 HALT'), 1)
        write(ctrl, 8)
        q['write16'](code + 2 * (4 ^ 3), 0x4a60)
        write(data + 0x408, 0xcafe)
        write(ctrl, 0)  # early publication survives reset release
        advance(1000)
        self.assertEqual(q['read32'](data + 0x100), 0xcafe)
        self.assertEqual(q['trace']().count('APU0 WAIT'), 2)

    def test_apu_atomic_faults_and_symbolic_reads(self):
        q = self.qtest_machine(trace_apu=True)
        ram, ctrl = 0x7b000000, 0x7c14071c
        def run(words):
            q['write32'](ctrl, 8)
            self.load_apu_program(q, words)
            q['write32'](ctrl, 0)
            q['clock_step'](10_000)
            return q['diagnostic']().splitlines()[-1]

        q['write32'](ram + 0x200, 0xdeadbeef)
        q['write16'](ram + 0xfffe, 0xfedc)
        # Second lane of the paired store crosses the 64 KiB window.
        stop = run([0xa4e0, 0x100, 0xa4e1, 0x7fff, 0x4303, 0x0960, 0xc45a, 0x45bb])
        self.assertIn('pc=0006 retired=4 writes=0 reason=data write outside window', stop)
        self.assertEqual(q['read32'](ram + 0x200), 0xdeadbeef)
        self.assertEqual(q['read16'](ram + 0xfffe), 0xfedc)
        q['write16'](0x7b020000 + 2 * (0x7fff ^ 3), 0xd7e6)
        self.assertIn('pc=7fff retired=1 writes=0 reason=truncated instruction',
                      run([0xa700, 0x7fff]))
        # One opaque result can be spilled/reloaded. A branch consuming it
        # stops before transfer. A bus read reports the byte's original PC.
        self.assertIn('symbolic predicate', run([0xafe1, 1, 0xd7e6, 0xdb01, 0, 0x50,
                     0xd7e6, 0xd300, 0, 0x50, 0x4a60, 0xd7ee, 0x1020, 0, 0]))
        q['read8'](ram + 0xa0)
        self.assertIn('off=00a0 unknown=ff origin=10000', q['diagnostic']())
        q['write32'](ram + 0xa0, 0xabcd)
        self.assertEqual(q['read32'](ram + 0xa0), 0xabcd)

    def test_apu_sp804_at_same_virtual_time(self):
        q = self.qtest_machine(trace_apu=True)
        ctrl, timer = 0x7c14071c, 0x7f020020
        # Direct LE32 read of the timer's APU word address, store into SRAM.
        self.load_apu_program(q, [0xd7e6, 0xd300, 0x3f81, 0x0012,
                                 0xd7e6, 0xdb00, 0, 0x80, 0xffff])
        q['write32'](timer, 1_000_000)
        q['write32'](timer + 8, 0x82)
        values = []
        for delta in (0, 80_000):
            q['clock_step'](delta)
            q['write32'](ctrl, 8)
            q['write32'](ctrl, 0)
            q['clock_step'](1000)
            values.append(q['read32'](timer + 4))
            self.assertEqual(q['read32'](0x7b000100), values[-1])
        self.assertGreater(values[0], values[1])

    def test_apu_independent_step_and_fill(self):
        for patch_word, addresses, values in (
                ((0x3d69, 0x20, 0x12), (0x3898, 0x38aa, 0x38bc), (0x260, 0x266, 0x26c)),
                ((0x3d6c, 6, 12), (0x3898, 0x38b8, 0x38d8), (0x260, 0x26c, 0x278))):
            with self.subTest(patch_word=patch_word):
                trace = self.check_apu_handshake(0x7b00a000, (0x2100, 1), patch_word)
                observed = re.findall(r'pc=39b0 .*off=(\w+) size=4 value=(\w+)', trace)
                self.assertEqual([(int(a, 16) // 2, int(v, 16)) for a, v in observed],
                                 list(zip(addresses, values)))
                # 664c clears a 22-halfword field, across repeated dual stores.
                stores = re.findall(r'pc=(?:6663|6668) .*off=(\w+) size=(\d+)', trace)
                touched = [int(a, 16) // 2 + j for a, n in stores
                           for j in range(int(n) // 2)]
                # Include the two neighboring guard halfwords in the check.
                self.assertEqual(sorted(a for a in touched if 0x97 <= a <= 0xae),
                                 list(range(0x98, 0xae)))

    def test_apu_signed_repeat_bounds(self):
        q = self.qtest_machine(trace_apu=True)
        ctrl = 0x7c14071c
        for k, (operand, count) in enumerate(((0xffff, 0), (0, 1), (0x7fff, 32768)), 1):
            # REP R2 with its prefix separator followed by a fixed-address store.
            q['write32'](ctrl, 8)
            self.load_apu_program(q, [0xa4e2, operand, 0x4309, 0x6062, 0xd4f6,
                                     0xd7e6, 0xdb00, 0, 0x80, 0xffff])
            q['write32'](ctrl, 0)
            q['clock_step'](1_000_000)
            self.assertEqual(q['trace']().count(f'APU0 STORE gen={k} '), count)
            self.assertIn(f'pc=0009 retired={4 + count} writes={count} ', q['diagnostic']())

    def test_apu_pl330_code_and_waiting_data(self):
        q = self.qtest_machine(trace_apu=True)
        ctrl, ram, code = 0x7c14071c, 0x7b000000, 0x7b020000
        def dma_word(src, dst):
            # PL330 channel 0, DMAMOV SAR/CCR/DAR; one 32-bit LD/ST; END.
            prog = b''.join(b'\xbc' + bytes([reg]) + struct.pack('<I', value)
                            for reg, value in ((0, src), (1, 2 << 1 | 2 << 15), (2, dst)))
            q['load'](0x110000, prog + bytes([0x04, 0x08, 0x00]))
            dma = 0x7f000000
            q['write32'](dma + 0xd08, 0xa0 << 16)  # manager DMAGO channel 0
            q['write32'](dma + 0xd0c, 0x110000)
            q['write32'](dma + 0xd04, 0)
            q['clock_step'](10_000)
            self.assertEqual(q['read32'](dma + 0x34), 0)  # channel fault status

        words = [0xd7e6, 0xd300, 0, 0x204, 0x4a60, 0xd7ee, 0x1020, 0xffff, 0xfff7,
                 0xa4e0, 0x1111, 0xd7e6, 0xdb00, 0, 0x80, 0xffff]
        self.load_apu_program(q, words)
        q['write32'](ctrl, 8)
        q['write32'](ctrl, 0)
        q['clock_step'](10_000)
        self.assertIn('APU0 WAIT', q['trace']())
        offset = 2 * (10 ^ 3)
        aligned = offset & ~3
        source = bytearray(struct.pack('<I', q['read32'](code + aligned)))
        struct.pack_into('<H', source, offset - aligned, 0x345)
        q['load'](0x110100, source)
        dma_word(0x110100, code + aligned)
        self.assertEqual(q['read16'](code + offset), 0x345)
        q['write32'](0x110100, ram + 0xb000)
        dma_word(0x110100, ram + 0x408)
        self.assertEqual(q['read32'](ram + 0x408), ram + 0xb000)
        self.assertEqual(q['read32'](ram + 0x100), 0x345, q['diagnostic']())

    def test_qemu_82_qtest_adc_and_configuration_windows(self):
        # qtest 加速器下只发 MMIO qtest 命令；不加载 NAND、固件或 shim。
        q = self.qtest_machine()
        read32, write32 = q['read32'], q['write32']
        adc0 = 0x7f030000

        # 未选通、选错通道以及仅选通未启动，均不得伪造电池采样。
        write32(adc0, 1)
        self.assertEqual(read32(adc0+0x40), 0)
        write32(adc0+0x0c, 1 << 10)
        write32(adc0, 1)
        self.assertEqual(read32(adc0+0x40), 0)
        write32(adc0+0x0c, 1 << 11)
        self.assertEqual(read32(adc0+0x40), 0)

        # 只有 ADC0 的通道 11 在 start 后锁存默认合成码 0x350。
        write32(adc0, 1)
        self.assertEqual(read32(adc0), 0)
        self.assertEqual(read32(adc0+0x40), 0x350)

        # 其余 ADC 实例即便选中同一位并启动，也不能冒充电池采样。
        for base in (0x7f031000, 0x7f032000):
            write32(base+0x0c, 1 << 11)
            write32(base, 1)
            self.assertEqual(read32(base+0x40), 0)

        # pipeline-config 窗口首尾可访问；body-config 使用固件中的半字访问宽度。
        for address, value in ((0x7c050000, 0xa55a892c),
                               (0x7c059ffc, 0x892a55a5)):
            write32(address, value)
            self.assertEqual(read32(address), value)
        for address, value in ((0x70500000, 0xa55a), (0x7050003e, 0x892c)):
            q['write16'](address, value)
            self.assertEqual(q['read16'](address), value)
        self.assertEqual(read32(0x70500000), 0xa55a)
        phase_words = range(0x7c0151f4, 0x7c015204, 4)
        for k, address in enumerate(phase_words):
            write32(address, 1 << k)
        self.assertEqual([read32(a) for a in phase_words], [1, 2, 4, 8])

    def test_qemu_82_qtest_sparse_table_registers(self):
        q = self.qtest_machine()
        offsets = [base+i for base in (0, 0x200) for i in (4, 8, 0x1c, 0x20, 0x24, 0x28)]
        offsets += [0x494, 0x4a4, 0x4a8, 0x4ac, 0x500]
        for off in offsets:
            q['write32'](0x7f0e0000 + off, 0x89200000 + off)
        for off in offsets:
            self.assertEqual(q['read32'](0x7f0e0000 + off), 0x89200000 + off)
        for hole in (0, 0xc, 0x20c, 0x498, 0x4b0, 0x504):
            q['write32'](0x7f0e0000 + hole, 0x12345678)
            self.assertEqual(q['read32'](0x7f0e0000 + hole), 0)
        # Independent parameter tables selected by program 0x251ac4.
        for bank, base in enumerate((0x7c008000, 0x7c00a000)):
            for offset in (0x6, 0xf6, 0x11c, 0x1ae, 0x1da):
                q['write16'](base + offset, bank << 12 | offset)
        for bank, base in enumerate((0x7c008000, 0x7c00a000)):
            for offset in (0x6, 0xf6, 0x11c, 0x1ae, 0x1da):
                self.assertEqual(q['read16'](base + offset), bank << 12 | offset)

    def test_qemu_82_qtest_adc_range_and_invalid_value(self):
        # 0 是可表示的最低（低电量端）采样；1023 是 10-bit 上界。
        for sample in (0, 1023):
            q = self.qtest_machine(sample)
            try:
                adc0 = 0x7f030000
                q['write32'](adc0+0x0c, 1 << 11)
                q['write32'](adc0, 1)
                self.assertEqual(q['read32'](adc0+0x40), sample)
            finally:
                q['stop']()

        invalid = subprocess.run(
            [self.qemu, '-M', 'mc892,battery-adc=1024', '-S', '-nodefaults',
             '-display', 'none', '-accel', 'tcg'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, timeout=20,
        )
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn('battery-adc must be a 10-bit sample (0..1023)', invalid.stdout)

    def test_qemu_82_qtest_ssp3_gpio_selected_three_byte_transactions(self):
        q = self.qtest_machine()
        read32, write32 = q['read32'], q['write32']
        ssp3 = 0x7f043000
        gpio_cs = 0x7f081c0c
        write32(ssp3, 7)                 # PL022 DSS=8 bits
        write32(ssp3+4, 2)               # enable SSP3

        def transfer(data):
            for value in data:
                write32(ssp3+8, value)
            return [read32(ssp3+8) for _ in data]

        # 未选中时数据不能改写寄存器；每条选中事务由独立 CS 窗口包围。
        write32(gpio_cs, 1 << 28)       # CS write strobe, inactive level
        self.assertEqual(transfer((0x04, 0x24, 0xc3)), [0, 0, 0])
        write32(gpio_cs, (1 << 28) | 1) # GPIO chip select active
        self.assertEqual(transfer((0x04, 0x24, 0xa6)), [0, 0, 0])
        write32(gpio_cs, 1 << 28)
        write32(gpio_cs, (1 << 28) | 1)
        self.assertEqual(transfer((0x04, 0x25, 0xff)), [0, 0, 0xa6])
        write32(gpio_cs, 1 << 28)

        # CS 中断会丢弃不完整命令；后续完整读取从新事务的第一个字节开始。
        write32(gpio_cs, (1 << 28) | 1)
        self.assertEqual(transfer((0x04,)), [0])
        write32(gpio_cs, 1 << 28)
        write32(gpio_cs, (1 << 28) | 1)
        self.assertEqual(transfer((0x04, 0x25, 0xff)), [0, 0, 0xa6])
        write32(gpio_cs, 1 << 28)

    def test_qemu_82_qtest_i2c_irq_wiring(self):
        q = self.qtest_machine()
        q['intercept_gic']()
        i2c = 0x7f058000
        q['write8'](i2c+0x00, 0x20)      # I2C interrupt enable
        q['write8'](i2c+0x0c, 0xa0)      # address 0x50, write
        q['write8'](i2c+0x04, 0xf0)      # output + master-TX + START
        self.assertTrue(q['read8'](i2c) & 0x10, 'I2C interrupt-pending bit not set')
        self.assertEqual(q['take_irqs'](), [('raise', 250)])

        q['write8'](i2c+0x04, 0)        # stop transfer, dropping the IRQ line
        self.assertEqual(q['take_irqs'](), [('lower', 250)])
        q['write8'](i2c, 0x20)           # acknowledge by clearing I2CCON[4]
        self.assertFalse(q['read8'](i2c) & 0x10)
        self.assertEqual(q['take_irqs'](), [])

    def test_qemu_82_qtest_ssp2_fifo_interrupt_does_not_raise_gpio_402(self):
        q = self.qtest_machine()
        mask = 0x7f042014
        # INTID 402 belongs to the GPIO control word acknowledged at 0x29db06.
        pending = 0x70001000 + 0x200 + 4 * (402 // 32)
        bit = 1 << (402 % 32)
        self.assertEqual(q['read32'](pending) & bit, 0)
        q['write32'](pending - 0x100, bit)
        q['write16'](mask, 8)  # TX threshold asserted by the empty PL022 FIFO
        self.assertEqual(q['read16'](0x7f04201c), 8)
        self.assertEqual(q['read32'](pending) & bit, 0)
        q['write16'](mask, 0)
        self.assertEqual(q['read16'](0x7f04201c), 0)
        self.assertEqual(q['read32'](pending) & bit, 0)

    def test_qemu_82_qtest_gic_distributor_reports_448_intids(self):
        q = self.qtest_machine()
        for cpu in range(4):
            with self.subTest(cpu=cpu):
                typer = q['read32'](0x70001004 + cpu * 0x8000)
                self.assertEqual((typer & 0x1f) + 1, 448 // 32)
                self.assertEqual(((typer >> 5) & 7) + 1, 4)

    def test_qemu_82_qtest_cpu3_gic_init_preserves_rtos_spis(self):
        q = self.qtest_machine()
        read, write = q['read32'], q['write32']
        rtos, linux = 0x70001000, 0x70019000
        # INTID 56 shares a target mask. INTID 57 belongs to Linux alone.
        write(rtos, 1)
        q['write8'](rtos + 0x838, 0x0c)
        q['write8'](rtos + 0x839, 0x08)
        q['write8'](rtos + 0x438, 0x30)
        write(rtos + 0xc0c, 2 << 16)
        write(rtos + 0x104, 0x03000000)

        write(linux, 0)
        q['write16'](linux + 0x838, 0x0008)
        q['write16'](linux + 0x438, 0xa0a0)
        write(linux + 0xc0c, 2 << 18)
        write(linux + 0x184, 0xffffffff)

        self.assertEqual(read(rtos), 1)
        self.assertEqual(q['read16'](rtos + 0x838), 0x000c)
        self.assertEqual(q['read16'](rtos + 0x438), 0xa030)
        self.assertEqual(read(rtos + 0xc0c), (2 << 18) | (2 << 16))
        self.assertEqual(read(rtos + 0x104), 0x01000000)
        # Linux can restore and enable its line. RTOS keeps control of its own.
        q['write8'](linux + 0x839, 8)
        write(linux + 0x104, 0x02000000)
        write(rtos + 0x184, 0x01000000)
        self.assertEqual(read(rtos + 0x104), 0x02000000)

    def wait_for_arm_fixture(self, q, address, expected):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if q['read32'](address) == expected:
                return
            time.sleep(0.01)
        self.fail(f'guest fixture did not publish {expected:#x} at {address:#x}')

    def test_qemu_82_qtest_sgi14_delivery_and_guest_eoi_on_cpu2_and_cpu3(self):
        q = self.qtest_machine(arm_fixture='''
    cpsid if
    mrc p15, 0, r7, c0, c0, 5
    and r7, r7, #3
    ldr r1, =0x70001000
    add r1, r1, r7, lsl #15
    add r2, r1, #0x1000
    ldr r6, =0x61000
    add r5, r6, r7, lsl #4
    mov r0, #1
    cmp r7, #0
    streq r0, [r1]             @ global GICD_CTLR, from CPU0
    str r0, [r2]               @ local GICC_CTLR
    mov r0, #0xff
    str r0, [r2, #4]
    cmp r7, #2
    blo nonparticipant
    ldr r0, =0x8000e
    streq r0, [r1, #0xf00]     @ CPU2 doorbell to CPU3
receive:
    ldr r0, [r2, #0x18]        @ HPPIR does not acknowledge
    cmp r0, #14
    bne receive
    ldr r0, [r2, #0x0c]        @ only the guest reads IAR
    str r0, [r5]
    cmp r7, #2
    biceq r0, r0, #0x1c00      @ stock RTOS EOIR write shape
    str r0, [r2, #0x10]
    str r0, [r5, #4]
    ldr r0, [r2, #0x14]        @ RPR returns to idle after EOI
    str r0, [r5, #8]
    ldr r0, =0x4000e
    strne r0, [r1, #0xf00]     @ CPU3 reply to CPU2
    b done
nonparticipant:
    ldr r0, [r6, #0x2c]
    ldr r3, [r6, #0x3c]
    cmp r0, #1
    cmpeq r3, #1
    bne nonparticipant
    ldr r0, [r2, #0x18]
    str r0, [r5]
done:
    mov r0, #1
    dmb ish
    str r0, [r5, #12]
1:  wfi
    b 1b
''')
        for cpu in range(4):
            self.wait_for_arm_fixture(q, 0x6100c + cpu * 16, 1)
        for cpu in (0, 1):
            self.assertEqual(q['read32'](0x61000 + cpu * 16), 1023)
        for cpu, expected in ((2, (0xc0e, 0x00e, 0xff)), (3, (0x80e, 0x80e, 0xff))):
            self.assertEqual(tuple(q['read32'](0x61000 + cpu * 16 + off) for off in (0, 4, 8)),
                             expected)

    def test_qemu_82_qtest_four_cores_share_icsm_exclusive_lock_pa(self):
        q = self.qtest_machine(arm_fixture='''
    cpsid if
    mrc p15, 0, r7, c0, c0, 5
    and r7, r7, #3
    ldr r0, =0x60200
    ldr r6, =0x61000
    add r5, r6, r7, lsl #3
    cmp r7, #0
    bne peer
    ldrex r1, [r0]
    str r1, [r5, #4]
    mov r1, #1
    dmb ish
    str r1, [r6, #0x24]
wait_peers:
    ldr r2, [r6, #0x24]
    cmp r2, #4
    bne wait_peers
    strex r3, r1, [r0]
    str r3, [r5, #8]
    ldr r2, [r0]
    str r2, [r6, #0x28]
    mov r2, #0
    str r2, [r0]
    dmb ish
    str r1, [r6]
    b halt
peer:
    ldr r1, [r6, #0x24]
    cmp r1, r7
    bne peer
    dmb ish
update:
    ldrex r1, [r0]
    add r2, r1, #1
    strex r3, r2, [r0]
    cmp r3, #0
    bne update
    str r1, [r5, #4]
    str r3, [r5, #8]
    dmb ish
    add r1, r7, #1
    str r1, [r6, #0x24]
halt:
    wfi
    b halt
''')
        self.wait_for_arm_fixture(q, 0x61000, 1)
        read = q['read32']
        for cpu, expected in enumerate(((0, 1), (0, 0), (1, 0), (2, 0))):
            self.assertEqual((read(0x61004 + cpu * 8), read(0x61008 + cpu * 8)), expected)
        self.assertEqual((read(0x61028), read(0x60200)), (3, 0))

    def test_qemu_82_qtest_uart0_pl011_tx_and_interrupt_mask(self):
        q = self.qtest_machine()
        q['intercept_gic']()
        uart = 0x7f050000
        self.assertEqual(q['read32'](uart + 0xfe0), 0x11)
        self.assertEqual(q['read32'](uart + 0x18) & 0x90, 0x90)  # TXFE | RXFE
        q['write32'](uart, ord('A'))
        self.assertEqual(q['read32'](uart + 0x3c) & 0x20, 0x20)  # Raw TX status
        self.assertEqual(q['read32'](uart + 0x40) & 0x20, 0)     # Masked TX status
        q['write32'](uart + 0x38, 0x20)
        self.assertEqual(q['read32'](uart + 0x40) & 0x20, 0x20)
        self.assertEqual(q['take_irqs'](), [('raise', 53)])
        q['write32'](uart + 0x44, 0x20)
        self.assertEqual(q['read32'](uart + 0x40) & 0x20, 0)
        self.assertEqual(q['take_irqs'](), [('lower', 53)])

    def test_qemu_82_qtest_pcie_link_up_preserves_elb_status(self):
        q = self.qtest_machine()
        status, control = 0x7c30c464, 0x7c30c47c
        q['write32'](status, 0x80500220)
        q['write32'](control, 0x40)
        self.assertEqual(q['read32'](status), 0x80500220)
        q['write32'](control, 0x41)
        self.assertEqual(q['read32'](status), 0x80500320)

    def test_qemu_82_qtest_linux_timer_56_and_57_are_level(self):
        q = self.qtest_machine()
        q['intercept_gic']()
        for channel in (20, 21):
            with self.subTest(channel=channel):
                timer = 0x7f02a000 + (channel - 20) * 0x20
                q['write32'](timer, 4)
                q['write32'](timer + 8, 0xb3)  # CONTROL[4] with IRQ enable
                q['clock_step'](1_000_000)
                self.assertEqual(q['read32'](timer + 0x10), 1)
                self.assertEqual(q['read32'](timer + 0x14), 1)
                self.assertEqual(q['take_irqs'](), [('raise', 4 + channel)])
                q['write32'](timer + 0x0c, 1)
                self.assertEqual(q['read32'](timer + 0x10), 0)
                self.assertEqual(q['take_irqs'](), [('lower', 4 + channel)])

    def test_qemu_82_qtest_timer_reload_edge_and_level_irq(self):
        q = self.qtest_machine()
        q['intercept_gic']()
        timer = 0x7f020000

        # CONTROL[4] emulates an edge pulse by clearing INTCLR on the IRQ rising edge.
        q['write32'](timer, 4)
        q['write32'](timer+8, 0xb3)      # enable, one-shot, 32-bit, IE, CONTROL[4]
        q['clock_step'](1_000_000)
        self.assertEqual(q['read32'](timer+0x10), 0)
        self.assertEqual(q['take_irqs'](), [('raise', 4), ('lower', 4)])

        # Reload by LOAD alone must restart the stopped single-shot timer.
        q['write32'](timer, 4)
        q['clock_step'](1_000_000)
        self.assertEqual(q['read32'](timer+0x10), 0)
        self.assertEqual(q['take_irqs'](), [('raise', 4), ('lower', 4)])

        # Standard level mode keeps RIS and the GIC input asserted until INTCLR.
        q['write32'](timer+8, 0xa3)      # same one-shot except CONTROL[4] is clear
        q['write32'](timer, 4)
        q['clock_step'](1_000_000)
        self.assertEqual(q['read32'](timer+0x10), 1)
        self.assertEqual(q['take_irqs'](), [('raise', 4)])
        q['write32'](timer+0x0c, 1)      # standard interrupt clear lowers the line
        self.assertEqual(q['read32'](timer+0x10), 0)
        self.assertEqual(q['take_irqs'](), [('lower', 4)])


if __name__=='__main__':
    unittest.main(verbosity=2)
