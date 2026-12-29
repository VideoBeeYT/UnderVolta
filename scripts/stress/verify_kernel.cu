// Deterministic compute fingerprint for GPU undervolt A/B. Build: nvcc -O3 -arch=sm_70 -o verify_kernel verify_kernel.cu
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <cuda_runtime.h>
#include <cuda_fp16.h>

__global__ void k_verify(float* out, int iters) {
    int tid = blockIdx.x * blockDim.x + threadIdx.x;
    float a = (float)((tid % 97) + 1) * 0.001f;
    float b = (float)((tid % 53) + 1) * 0.002f;
    float c = (float)((tid % 31) + 1) * 0.003f;
    float d = (float)((tid % 17) + 1) * 0.004f;
    for (int i = 0; i < iters; ++i) {
        a = fmaf(a, 0.999999f, b * 1e-7f + 1e-6f);
        b = fmaf(b, 0.999998f, c * 1e-7f + 2e-6f);
        c = fmaf(c, 0.999997f, d * 1e-7f + 3e-6f);
        d = fmaf(d, 0.999996f, a * 1e-7f + 4e-6f);
    }
    if ((tid & 1023) == 0) out[tid >> 10] = a + b * 3.0f + c * 7.0f + d * 11.0f;
}

int main(int argc, char** argv) {
    int dev = argc > 1 ? atoi(argv[1]) : 0;
    cudaDeviceProp p; if (cudaGetDeviceProperties(&p, dev)) return 1;
    cudaSetDevice(dev);
    float* d; cudaMalloc(&d, 4096 * sizeof(float));
    cudaMemset(d, 0, 4096 * sizeof(float));
    k_verify<<<4096, 256>>>(d, 200000);
    cudaDeviceSynchronize();
    float h[4096]; cudaMemcpy(h, d, sizeof(h), cudaMemcpyDeviceToHost);
    double sum = 0; uint64_t bits = 0;
    for (int i = 0; i < 4096; ++i) { sum += h[i]; uint32_t u; memcpy(&u, &h[i], 4); bits ^= ((uint64_t)u * 0x9E3779B97F4A7C15ULL) + (bits << 6) + (bits >> 2); }
    printf("name=%s sum=%.9g hash=%016llx\n", p.name, sum, (unsigned long long)bits);
    char bdf[32]; cudaDeviceGetPCIBusId(bdf, sizeof(bdf), dev); printf("bdf=%s\n", bdf);
    cudaFree(d);
    return 0;
}
