    %core_0_3 = aie.core(%tile_0_3) {
      %c1_i32 = arith.constant 1 : i32 loc(#loc18)
      aie.use_lock(%p06_output__prodlock0, AcquireGreaterEqual, %c1_i32) loc(#loc19)
      aie.use_lock(%observer_gate, Release, %c1_i32) loc(#loc20)
      func.call @p06_observer_syncpoint() : () -> () loc(#loc21)
      func.call @p06_observer_delay() : () -> () loc(#loc22)
      func.call @p06_observer_mutate(%shared) : (memref<64xi32>) -> () loc(#loc23)
      func.call @p06_observe(%shared, %p06_output__buf0) : (memref<64xi32>, memref<64xi32>) -> () loc(#loc24)
      aie.use_lock(%p06_output__conslock0, Release, %c1_i32) loc(#loc25)
      aie.end loc(#loc26)
    }
