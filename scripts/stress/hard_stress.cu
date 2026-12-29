// Heavier combined tensor-core (mma.m8n8k4) + FP32 FFMA stress + deterministic hash.
// Build: nvcc -O3 -arch=sm_70 -o hard_stress hard_stress.cu
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <cuda_runtime.h>

__global__ void k_hard(float* out, int iters) {
    int tid = blockIdx.x * blockDim.x + threadIdx.x;
    uint32_t a0 = 0x3c003c00u ^ ((tid & 7) << 16);
    uint32_t a1 = 0x38003800u ^ ((tid & 15) << 12);
    uint32_t b0 = 0x3c003c00u ^ ((tid & 3) << 20);
    uint32_t b1 = 0x34003400u ^ ((tid & 31) << 8);
    float c0 = 0.f, c1 = 0.f, c2 = 0.f, c3 = 0.f, c4 = 0.f, c5 = 0.f, c6 = 0.f, c7 = 0.f;
    float f0 = (float)(tid & 63) * 1e-4f, f1 = f0 + 1e-3f, f2 = f0 + 2e-3f, f3 = f0 + 3e-3f;
    float f4 = f0 + 4e-3f, f5 = f0 + 5e-3f, f6 = f0 + 6e-3f, f7 = f0 + 7e-3f;
    for (int i = 0; i < iters; ++i) {
        asm volatile(
            "mma.sync.aligned.m8n8k4.row.col.f32.f16.f16.f32 "
            "{%0,%1,%2,%3,%4,%5,%6,%7}, {%8,%9}, {%10,%11}, {%0,%1,%2,%3,%4,%5,%6,%7};\n"
            : "+f"(c0), "+f"(c1), "+f"(c2), "+f"(c3), "+f"(c4), "+f"(c5), "+f"(c6), "+f"(c7)
            : "r"(a0), "r"(a1), "r"(b0), "r"(b1));
        f0 = fmaf(f0, 0.999999f, 1.0e-7f); f1 = fmaf(f1, 0.999998f, 2.0e-7f);
        f2 = fmaf(f2, 0.999997f, 3.0e-7f); f3 = fmaf(f3, 0.999996f, 4.0e-7f);
        f4 = fmaf(f4, 0.999995f, 5.0e-7f); f5 = fmaf(f5, 0.999994f, 6.0e-7f);
        f6 = fmaf(f6, 0.999993f, 7.0e-7f); f7 = fmaf(f7, 0.999992f, 8.0e-7f);
        a0 ^= (uint32_t)(i & 3) << 13; b1 ^= (uint32_t)(i & 1) << 17;
    }
    if ((tid & 255) == 0) {
        float r = (c0 + c1 * 3.f) + (c2 * 7.f + c3 * 11.f) + (c4 * 13.f + c5 * 17.f) + (c6 * 19.f + c7 * 23.f);
        r += (f0 + f1 * 2.f) + (f2 * 3.f + f3 * 5.f) + (f4 * 7.f + f5 * 11.f) + (f6 * 13.f + f7 * 17.f);
        out[tid >> 8] = r;
    }
}

int main(int argc, char** argv) {
    int dev = argc > 1 ? atoi(argv[1]) : 0;
    int iters = argc > 2 ? atoi(argv[2]) : 100000;
    cudaDeviceProp p; if (cudaGetDeviceProperties(&p, dev)) return 1;
    cudaSetDevice(dev);
    float* d; cudaMalloc(&d, 16384 * sizeof(float));
    cudaMemset(d, 0, 16384 * sizeof(float));
    cudaEvent_t e0, e1; cudaEventCreate(&e0); cudaEventCreate(&e1);
    cudaEventRecord(e0);
    k_hard<<<1280, 256>>>(d, iters);
    cudaError_t e = cudaDeviceSynchronize();
    cudaEventRecord(e1); cudaEventSynchronize(e1);
    float ms = 0; cudaEventElapsedTime(&ms, e0, e1);
    if (e != cudaSuccess) { printf("CUDAERR %s\n", cudaGetErrorString(e)); return 1; }
    float h[16384]; cudaMemcpy(h, d, sizeof(h), cudaMemcpyDeviceToHost);
    double sum = 0; uint64_t bits = 0;
    for (int i = 0; i < 16384; ++i) { sum += h[i]; uint32_t u; memcpy(&u, &h[i], 4);
        bits ^= ((uint64_t)u * 0x9E3779B97F4A7C15ULL) + (bits << 6) + (bits >> 2); }
    char bdf[32]; cudaDeviceGetPCIBusId(bdf, sizeof(bdf), dev);
    printf("bdf=%s iters=%d ms=%.1f sum=%.9g hash=%016llx\n", bdf, iters, ms, sum, (unsigned long long)bits);
    cudaFree(d);
    return 0;
}
