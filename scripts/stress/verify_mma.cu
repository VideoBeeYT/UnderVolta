// Deterministic tensor-core (mma.m8n8k4 f32-acc) fingerprint for undervolt A/B.
// Build: nvcc -O3 -arch=sm_70 -o verify_mma verify_mma.cu
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <cuda_runtime.h>

__global__ void k_mma(float* out, int iters) {
    int tid = blockIdx.x * blockDim.x + threadIdx.x;
    uint32_t a0 = 0x3c003c00u ^ ((tid & 7) << 16);
    uint32_t a1 = 0x38003800u ^ ((tid & 15) << 12);
    uint32_t b0 = 0x3c003c00u ^ ((tid & 3) << 20);
    uint32_t b1 = 0x34003400u ^ ((tid & 31) << 8);
    float c0 = 0.f, c1 = 0.f, c2 = 0.f, c3 = 0.f, c4 = 0.f, c5 = 0.f, c6 = 0.f, c7 = 0.f;
    for (int i = 0; i < iters; ++i) {
        asm volatile(
            "mma.sync.aligned.m8n8k4.row.col.f32.f16.f16.f32 "
            "{%0,%1,%2,%3,%4,%5,%6,%7}, {%8,%9}, {%10,%11}, {%0,%1,%2,%3,%4,%5,%6,%7};\n"
            : "+f"(c0), "+f"(c1), "+f"(c2), "+f"(c3), "+f"(c4), "+f"(c5), "+f"(c6), "+f"(c7)
            : "r"(a0), "r"(a1), "r"(b0), "r"(b1));
        a0 ^= (uint32_t)(i & 3) << 13;
        b1 ^= (uint32_t)(i & 1) << 17;
    }
    if ((tid & 255) == 0) out[tid >> 8] = (c0 + c1 * 3.f) + (c2 * 7.f + c3 * 11.f) + (c4 * 13.f + c5 * 17.f) + (c6 * 19.f + c7 * 23.f);
}

int main(int argc, char** argv) {
    int dev = argc > 1 ? atoi(argv[1]) : 0;
    cudaDeviceProp p; if (cudaGetDeviceProperties(&p, dev)) return 1;
    cudaSetDevice(dev);
    float* d; cudaMalloc(&d, 8192 * sizeof(float));
    cudaMemset(d, 0, 8192 * sizeof(float));
    k_mma<<<1024, 256>>>(d, 100000);
    cudaError_t e = cudaDeviceSynchronize();
    if (e != cudaSuccess) { printf("CUDAERR %s\n", cudaGetErrorString(e)); return 1; }
    float h[8192]; cudaMemcpy(h, d, sizeof(h), cudaMemcpyDeviceToHost);
    double sum = 0; uint64_t bits = 0;
    for (int i = 0; i < 8192; ++i) { sum += h[i]; uint32_t u; memcpy(&u, &h[i], 4);
        bits ^= ((uint64_t)u * 0x9E3779B97F4A7C15ULL) + (bits << 6) + (bits >> 2); }
    char bdf[32]; cudaDeviceGetPCIBusId(bdf, sizeof(bdf), dev);
    printf("bdf=%s sum=%.9g hash=%016llx\n", bdf, sum, (unsigned long long)bits);
    cudaFree(d);
    return 0;
}
