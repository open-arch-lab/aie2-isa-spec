// Negative fixture: adding the target Core route onto the observer's DMA output circuit.
aie.switchbox(%tile_0_3) {
  aie.connect<Core : 0, South : 3>
  aie.connect<South : 3, DMA : 0>
}
