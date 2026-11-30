kernel: Leave the thin-film code out of the kernels when no material uses it

`detectFeatures` marks `FILM` when a material has `filmThickness > 0`, and the film blocks in `bsdfEval` and `transmissionFresnel` are wrapped in `ifFeature( 'FILM' )`, the same way as sheen. `transmissionFresnel` is built into every kernel that has the glass lobe, so guarding only `bsdfEval` would leave `filmFresnel` in the kernel.

Tested at 512x384, 32 samples. Renders match the previous version pixel for pixel in all four cases. Samples/s, median of 3:

| | before | after |
|---|---|---|
| megakernel, no film | 20.7 | 11.4 |
| megakernel, film | 20.9 | 20.8 |
| wavefront, no film | 15.8 | 16.7 |
