# SPDX-License-Identifier: GPL-2.0-only
"""Run ONE unchanged .S1P before and after the upstream Core upgrade."""
import hashlib
import struct
import unittest
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ
from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_R0
from arm import BASE, CAM, OUT, SLOT, STATE, WORK, Core


class UpgradeTests(unittest.TestCase):
    def test_same_binary_across_upgrade(self):
        blob = (OUT/"FLASH.S1P").read_bytes()
        digest = hashlib.sha256(blob).hexdigest()
        before = Core(blob=blob,variant="core23")
        after = Core(blob=blob)
        for c,minor in [(before,3),(after,4)]:
            api = c.s["g_sdk_api"]
            tail_reads=[]
            def trace(u,access,address,size,value,ctx):
                pc=u.reg_read(UC_ARM_REG_PC)
                if BASE<=pc<BASE+SLOT and address>=api+c.word(api+4):
                    tail_reads.append((pc,address))
            c.u.hook_add(UC_HOOK_MEM_READ,trace,None,api,api+350)
            c.load()
            self.assertEqual(c.word(STATE+20),1,c.log)
            self.assertEqual(c.word(STATE+24),0,c.log)
            self.assertEqual(c.word(api),(minor<<16)|2)
            c.main("快门校准")
            self.assertIn("2."+str(minor),c.value("运行时版本"))
            if minor==3:
                c.button(16,16)
                self.assertIn("需 Core 2.4",c.toast())
                c.main("松开后静默两秒停录")
                c.button(16)
                self.assertIn("需 Core 2.4",c.toast())
            else:
                c.learn()
                self.assertEqual(c.toast(),"快门校准完成")
            c.go("手动降功率")
            self.assertEqual(c.value("等效闪光亮度"),"1/32  ISO 200")
            c.go("拍摄节奏")
            if minor==3:
                c.button(8,2)
                self.assertIn("需 Core 2.4",c.toast())
                c.button(4)
            c.button(16,128)
            self.assertEqual(c.value("拍摄节奏"),"JPEG 800 ms")
            c.record()
            t=c.ms+200
            c.clock(t-120)
            c.packet(0x100,0x100,check=True)
            c.clock(t)
            c.packet(0x300,0x200,check=True)
            for gap in [149,339,520]:
                c.photo(t+gap)
            c.clock(t+580)
            c.packet(0,released=0x300,check=True)
            c.tick(t+1380)
            self.assertIn("间隔已到",c.toast())
            c.record()
            c.go("记录回看")
            self.assertEqual(c.value("全按至 JPEG  TK"),"--" if minor==3 else "149")
            self.assertEqual(c.value("JPEG 间隔  TK"),"190 / 181")
            data=c.export()
            hdr=struct.unpack_from("<20I",data)
            self.assertEqual(hdr[6],0 if minor==3 else 1)
            self.assertEqual(hdr[12],3 if minor==3 else 7)
            self.assertEqual(hdr[17],(2<<16)|minor)
            self.assertEqual(c.fs[CAM+"FLASH.S1P"],blob)
            c.call("s1_deinit_run_all",0)
            self.assertEqual(tail_reads,[])
            (OUT/f"upgrade-2{minor}.SFT").write_bytes(data)
            print(f"Core 2.{minor}: same FLASH.S1P {digest}, {hdr[12]} events")

    def test_future_append_only_fixture(self):
        # A synthetic table with a longer tail checks forward negotiation only.
        # It does not certify an unreleased version of the upstream project.
        c=Core()
        def new_table(u,address,size,ctx):
            api=c.s["g_sdk_api"]
            length=c.word(api+4)
            longer = WORK+0x6000
            u.mem_write(longer,c.bytes(api,length)+b"\xa5"*16)
            c.write32(longer,0x00050002,length+16)
            u.reg_write(UC_ARM_REG_R0,longer)
        c.u.hook_add(UC_HOOK_CODE,new_table,None,BASE,BASE)
        c.load()
        self.assertEqual((c.word(STATE+20),c.word(STATE+24)),(1,0))
        c.learn()
        self.assertEqual(c.toast(),"快门校准完成")
        c.go("手动降功率")
        self.assertEqual(c.value("等效闪光亮度"),"1/32  ISO 200")


if __name__=="__main__":
    unittest.main(verbosity=2)
