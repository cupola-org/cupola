# MorphQPV Figure 11 standalone replay

Figure 11b rendered from the original [MorphQPV source at `ab704fb7`](https://github.com/JanusQ/MorphQPV/tree/ab704fb7bbba4297c5338c61cef6975565b8c241). Figure 11a completed all 18 timing trials with the [compressed diagnostic patch](figure11a-direct-source.diff.gz). Both plots passed Cupola’s file checks. These runs used the artifact scripts directly in Ubuntu 24.04 x86-64 Docker on Apple Silicon, with Python 3.9.25 and the dependency snapshot from the Figure 12 replay. [Image ID](image.txt) · [Dependencies](dependencies.txt)

## Figure 11a

The run completed in 33 minutes and 29 seconds. The CSV contains two repetitions for each combination of Grover, randomized benchmarking, and QNN circuits at 6, 8, and 10 qubits. Every timing and shot value was positive and finite. Each state tomography estimate matched the product of gate latency, shots, and the authors’ factor of 10. Matplotlib used a fallback for Times New Roman. [Compressed plot](figure11a.svg.gz) · [Timing CSV](figure11a.csv) · [Validation](figure11a-validation.json)

Means across the six observations at each circuit size, in seconds.

| Qubits | Simulation | Inference | State tomography estimate | Process tomography estimate |
| --- | ---: | ---: | ---: | ---: |
| 6 | 0.454 | 0.519 | 2.10 | 8,147 |
| 8 | 0.592 | 0.520 | 35.79 | 701,619 |
| 10 | 6.907 | 0.688 | 846.23 | 73,759,656 |

The original script failed on the missing `morphQPV.execute_engine.evaluateCloud` import. The diagnostic makes the IBM cloud import optional, adapts the circuit builders to the installed Qiskit API, and uses a three-process pool to work around Ray startup. It also computes pure-state fidelity by applying the circuit adjoint to the target state once, then comparing the prepared input to that reference. Fixed-seed six-qubit Grover and QNN probes matched the original prepared state, final infidelity, and shot estimate. Direct application of the same Pauli rotations to the ten-qubit state vector matched PennyLane’s state preparation with a maximum amplitude difference of 1.49 × 10⁻¹³ in the probe.

The simulation and inference fields use the authors’ timing boundaries. The inference timer excludes sampling and does not explicitly synchronize JAX. The tomography bars use modeled gate latency and inferred shot counts, and the process tomography estimate includes random variation. Treat the timings as observations for this Docker environment. [Timing source](https://github.com/JanusQ/MorphQPV/blob/ab704fb7bbba4297c5338c61cef6975565b8c241/examples/fig11a-theorem1.py)

## Figure 11b

The SVG contains 1,670 finite vector paths. The original script emitted warnings for the logarithm at zero and 3D projection, and Matplotlib substituted a font. The figure plots a theoretical probability surface with random perturbations. Both plots are archived as SVGs. For example, decompress this one with `gzip -dc figure11b.svg.gz > figure11b.svg`. [Compressed plot](figure11b.svg.gz) · [Validation](figure11b-validation.json)

## Numerical reference in Cupola

Use the [Figure 12 confidence data](../../refs/fig12-confidence/distribution_samples64.csv) for numeric comparisons. The standalone Figure 12 runs produced 128 summary rows and 25,600 detailed observations each, with Pearson correlations of 0.992 on Chameleon and 0.994 in Docker against the reference. Both passed the oracle’s 0.70 threshold. For Figure 11 the oracle checks for the generated SVGs. [Oracle PR](https://github.com/cupola-org/cupola/pull/233)
