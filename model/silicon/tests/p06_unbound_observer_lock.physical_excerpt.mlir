module {
  aie.device(npu1_1col) {
    %tested_lock = aie.lock(%tile_0_2, 14) {init = 0 : i32, sym_name = "tested_lock"} loc(#loc7)
    %observer_gate = aie.lock(%tile_0_2, 15) {init = 0 : i32, sym_name = "observer_gate"} loc(#loc8)
    %core_0_3 = aie.core(%tile_0_3) {
    %c1_i32 = arith.constant 1 : i32 loc(#loc15)
    aie.use_lock(%p06_output__prodlock0, AcquireGreaterEqual, %c1_i32) loc(#loc16)
    func.call @p06_observe(%shared, %p06_output__buf0) : (memref<64xi32>, memref<64xi32>) -> () loc(#loc17)
    aie.use_lock(%p06_output__conslock0, Release, %c1_i32) loc(#loc18)
    aie.end loc(#loc19)
  }
}
