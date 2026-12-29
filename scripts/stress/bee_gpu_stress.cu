// BeeUndervolt-V100 hard GPU stress + deterministic verify tool.
// Build: nvcc -O3 -arch=sm_70 -o bee_gpu_stress bee_gpu_stress.cu
//
// Modes:
//   --mode verify    deterministic fixed-workload run; prints TC/FFMA/ALU/FP64 and
//                    HBM memory-integrity hashes as "BEE_STRESS_JSON {...}".
//   --mode stress    timed run; --workload mix (default), tc, or mem. In mix mode
//                    Tensor Core + FP32 FFMA + FP64 + integer + HBM integrity run
//                    concurrently to stress voltage droop, ECC, and HBM pages.
//
// The program only tests one GPU (use --device N). It never changes clocks or
// power limits; the guard/CLI monitors ECC, Xid, clocks and temperature.
#include <cuda_runtime.h>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <string>
#include <thread>
#include <vector>

#define CK(x) do { cudaError_t _e = (x); if (_e != cudaSuccess) { \
  std::fprintf(stderr, "CUDAERR %s at %s:%d: %s\n", #x, __FILE__, __LINE__, cudaGetErrorString(_e)); \
  return 1; } } while (0)

static __device__ __forceinline__ unsigned long long mix64(unsigned long long x) {
  x ^= x >> 30; x *= 0xbf58476d1ce4e5b9ULL;
  x ^= x >> 27; x *= 0x94d049bb133111ebULL;
  return x ^ (x >> 31);
}

static __device__ __forceinline__ uint4 make_pat(unsigned long long idx, uint32_t pass, uint32_t seed) {
  unsigned long long a = mix64(idx ^ (static_cast<unsigned long long>(pass) << 32) ^ seed);
  unsigned long long b = mix64(a ^ 0x9e3779b97f4a7c15ULL);
  uint4 v;
  v.x = static_cast<uint32_t>(a);
  v.y = static_cast<uint32_t>(a >> 32);
  v.z = static_cast<uint32_t>(b);
  v.w = static_cast<uint32_t>(b >> 32);
  return v;
}

// ---------------------------------------------------------------------------
// Tensor Core + FP32 FFMA + FP64 + integer ALU stress.
// Deterministic for verify when iters is fixed; stress mode runs until stop flag.
// ---------------------------------------------------------------------------
__global__ void __launch_bounds__(256) k_tc_ffma_alu_fp64(
    float* __restrict__ out, double* __restrict__ out64, int iters,
    const volatile int* __restrict__ stop) {
  const int tid = static_cast<int>(blockIdx.x) * blockDim.x + threadIdx.x;
  uint32_t a0 = 0x3c003c00u ^ ((tid & 7) << 16);
  uint32_t a1 = 0x38003800u ^ ((tid & 15) << 12);
  uint32_t b0 = 0x3c003c00u ^ ((tid & 3) << 20);
  uint32_t b1 = 0x34003400u ^ ((tid & 31) << 8);
  float c0 = 0.f, c1 = 0.f, c2 = 0.f, c3 = 0.f, c4 = 0.f, c5 = 0.f, c6 = 0.f, c7 = 0.f;
  float f0 = (float)(tid & 63) * 1e-4f, f1 = f0 + 1e-3f, f2 = f0 + 2e-3f, f3 = f0 + 3e-3f;
  float f4 = f0 + 4e-3f, f5 = f0 + 5e-3f, f6 = f0 + 6e-3f, f7 = f0 + 7e-3f;
  double d0 = (double)(tid & 31) * 1e-6 + 0.25;
  double d1 = d0 + 0.125, d2 = d0 + 0.5, d3 = d0 + 0.75;
  uint32_t i0 = static_cast<uint32_t>(tid) * 2654435761u, i1 = i0 ^ 0xa5a5a5a5u;
  const int lim = iters > 0 ? iters : 0x7fffffff;
  int done = 0;
  for (int i = 0; i < lim; ++i) {
    if ((i & 1023) == 0 && stop && *stop) break;
    asm volatile(
        "mma.sync.aligned.m8n8k4.row.col.f32.f16.f16.f32 "
        "{%0,%1,%2,%3,%4,%5,%6,%7}, {%8,%9}, {%10,%11}, {%0,%1,%2,%3,%4,%5,%6,%7};\n"
        : "+f"(c0), "+f"(c1), "+f"(c2), "+f"(c3), "+f"(c4), "+f"(c5), "+f"(c6), "+f"(c7)
        : "r"(a0), "r"(a1), "r"(b0), "r"(b1));
    f0 = fmaf(f0, 0.999999f, 1.0e-7f); f1 = fmaf(f1, 0.999998f, 2.0e-7f);
    f2 = fmaf(f2, 0.999997f, 3.0e-7f); f3 = fmaf(f3, 0.999996f, 4.0e-7f);
    f4 = fmaf(f4, 0.999995f, 5.0e-7f); f5 = fmaf(f5, 0.999994f, 6.0e-7f);
    f6 = fmaf(f6, 0.999993f, 7.0e-7f); f7 = fmaf(f7, 0.999992f, 8.0e-7f);
    d0 = fma(d0, 0.999999, 1.0e-9); d1 = fma(d1, 0.999998, 2.0e-9);
    d2 = fma(d2, 0.999997, 3.0e-9); d3 = fma(d3, 0.999996, 4.0e-9);
    i0 = (i0 ^ (i1 >> 7)) * 1664525u + 1013904223u;
    i1 = (i1 + i0) ^ (i0 >> 13);
    a0 ^= static_cast<uint32_t>(i & 3) << 13;
    b1 ^= static_cast<uint32_t>(i & 1) << 17;
    ++done;
  }
  float r = (c0 + c1 * 3.f) + (c2 * 7.f + c3 * 11.f) + (c4 * 13.f + c5 * 17.f) + (c6 * 19.f + c7 * 23.f);
  r += (f0 + f1 * 2.f) + (f2 * 3.f + f3 * 5.f) + (f4 * 7.f + f5 * 11.f) + (f6 * 13.f + f7 * 17.f);
  r += static_cast<float>(i0 & 0xffffu) * 1e-4f + static_cast<float>(i1 & 0xffffu) * 1e-5f;
  if (out) out[tid] = r + static_cast<float>(done) * 1e-9f;
  if (out64) out64[tid] = (d0 + d1 * 1.5) + (d2 * 2.25 + d3 * 3.125);
}

// ---------------------------------------------------------------------------
// HBM pattern fill + verify integrity kernels (full buffer, uint4 accesses).
// ---------------------------------------------------------------------------
__global__ void __launch_bounds__(256) k_mem_fill(uint4* __restrict__ buf, size_t n4,
                                                   uint32_t pass, uint32_t seed) {
  const size_t stride = static_cast<size_t>(gridDim.x) * blockDim.x;
  for (size_t i = static_cast<size_t>(blockIdx.x) * blockDim.x + threadIdx.x; i < n4; i += stride)
    buf[i] = make_pat(static_cast<unsigned long long>(i), pass, seed);
}

__global__ void __launch_bounds__(256) k_mem_check(const uint4* __restrict__ buf, size_t n4,
                                                    uint32_t pass, uint32_t seed,
                                                    unsigned long long* __restrict__ out,
                                                    unsigned long long* __restrict__ errs) {
  const size_t stride = static_cast<size_t>(gridDim.x) * blockDim.x;
  unsigned long long h = 0x9e3779b97f4a7c15ULL;
  for (size_t i = static_cast<size_t>(blockIdx.x) * blockDim.x + threadIdx.x; i < n4; i += stride) {
    const uint4 got = buf[i];
    const uint4 want = make_pat(static_cast<unsigned long long>(i), pass, seed);
    if (got.x != want.x || got.y != want.y || got.z != want.z || got.w != want.w) {
      if (errs) atomicAdd(errs, 1ULL);
    }
    h ^= mix64((static_cast<unsigned long long>(got.x) << 32) ^ got.y ^
               (static_cast<unsigned long long>(got.z) << 16) ^ got.w ^ (static_cast<unsigned long long>(i) << 7));
    h = (h << 13) | (h >> 51);
  }
  if (out) out[static_cast<size_t>(blockIdx.x) * blockDim.x + threadIdx.x] = h;
}

static unsigned long long hash_floats(const std::vector<float>& v) {
  unsigned long long h = 0x9e3779b97f4a7c15ULL;
  for (float f : v) {
    uint32_t u; std::memcpy(&u, &f, 4);
    h ^= static_cast<unsigned long long>(u) * 0x9e3779b97f4a7c15ULL + (h << 6) + (h >> 2);
  }
  return h;
}
static unsigned long long hash_u64(const std::vector<unsigned long long>& v) {
  unsigned long long h = 0xcbf29ce484222325ULL;
  for (auto x : v) { h ^= x; h *= 0x100000001b3ULL; h ^= h >> 29; }
  return h;
}
static unsigned long long hash_doubles(const std::vector<double>& v) {
  unsigned long long h = 0x9e3779b97f4a7c15ULL;
  for (double d : v) {
    unsigned long long u; std::memcpy(&u, &d, 8);
    h ^= u + 0x9e3779b97f4a7c15ULL + (h << 6) + (h >> 2);
  }
  return h;
}

int main(int argc, char** argv) {
  int dev = 0;
  std::string mode = "stress", workload = "mix";
  double seconds = 10.0;
  int mem_mb = 1024;
  int verify_iters = 20000;
  for (int i = 1; i < argc; ++i) {
    std::string a = argv[i];
    auto next = [&]() -> const char* { return (i + 1 < argc) ? argv[++i] : ""; };
    if (a == "--device") dev = std::atoi(next());
    else if (a == "--mode") mode = next();
    else if (a == "--workload") workload = next();
    else if (a == "--seconds") seconds = std::atof(next());
    else if (a == "--mem-mb") mem_mb = std::atoi(next());
    else if (a == "--iters") verify_iters = std::atoi(next());
    else if (a == "--help") {
      std::printf("usage: bee_gpu_stress --device N [--mode verify|stress] [--workload mix|tc|mem] "
                  "[--seconds S] [--mem-mb M] [--iters N]\n");
      return 0;
    }
  }
  CK(cudaSetDevice(dev));
  cudaDeviceProp prop{};
  CK(cudaGetDeviceProperties(&prop, dev));
  char bdf[32] = {0};
  cudaDeviceGetPCIBusId(bdf, sizeof(bdf), dev);

  size_t free_b = 0, total_b = 0;
  CK(cudaMemGetInfo(&free_b, &total_b));
  const size_t max_bytes = (free_b > (256ULL << 20)) ? (free_b / 2) : (64ULL << 20);
  size_t mem_bytes = static_cast<size_t>(mem_mb) << 20;
  if (mem_bytes > max_bytes) mem_bytes = max_bytes & ~size_t(15);
  if (mem_bytes < (16ULL << 20)) mem_bytes = 16ULL << 20;
  const size_t n4 = mem_bytes / sizeof(uint4);

  const int tc_blocks = 1280, tc_threads = 256, mem_blocks = 1024, mem_threads = 256;
  const size_t n_tc = static_cast<size_t>(tc_blocks) * tc_threads;
  const size_t n_mem_out = static_cast<size_t>(mem_blocks) * mem_threads;

  float* d_tc = nullptr; double* d_dc = nullptr;
  uint4* d_buf = nullptr; unsigned long long* d_mh = nullptr; unsigned long long* d_err = nullptr;
  int* h_stop = nullptr; int* d_stop = nullptr;
  CK(cudaMalloc(&d_tc, n_tc * sizeof(float)));
  CK(cudaMalloc(&d_dc, n_tc * sizeof(double)));
  CK(cudaMalloc(&d_buf, mem_bytes));
  CK(cudaMalloc(&d_mh, n_mem_out * sizeof(unsigned long long)));
  CK(cudaMalloc(&d_err, sizeof(unsigned long long)));
  CK(cudaHostAlloc(&h_stop, sizeof(int), cudaHostAllocMapped));
  CK(cudaHostGetDevicePointer(&d_stop, h_stop, 0));
  *h_stop = 0;

  if (mode == "verify") {
    CK(cudaMemset(d_tc, 0, n_tc * sizeof(float)));
    CK(cudaMemset(d_dc, 0, n_tc * sizeof(double)));
    k_tc_ffma_alu_fp64<<<tc_blocks, tc_threads>>>(d_tc, d_dc, verify_iters, nullptr);
    CK(cudaGetLastError());
    CK(cudaDeviceSynchronize());
    std::vector<float> h_tc(n_tc);
    std::vector<double> h_dc(n_tc);
    CK(cudaMemcpy(h_tc.data(), d_tc, n_tc * sizeof(float), cudaMemcpyDeviceToHost));
    CK(cudaMemcpy(h_dc.data(), d_dc, n_tc * sizeof(double), cudaMemcpyDeviceToHost));
    unsigned long long mem_hash = 0, mem_err = 0;
    for (uint32_t pass = 0; pass < 2; ++pass) {
      k_mem_fill<<<mem_blocks, mem_threads>>>(d_buf, n4, pass, 0x51f15e5u);
      CK(cudaGetLastError());
      CK(cudaMemset(d_err, 0, sizeof(unsigned long long)));
      k_mem_check<<<mem_blocks, mem_threads>>>(d_buf, n4, pass, 0x51f15e5u, d_mh, d_err);
      CK(cudaGetLastError());
      CK(cudaDeviceSynchronize());
      std::vector<unsigned long long> h_mh(n_mem_out);
      CK(cudaMemcpy(h_mh.data(), d_mh, n_mem_out * sizeof(unsigned long long), cudaMemcpyDeviceToHost));
      CK(cudaMemcpy(&mem_err, d_err, sizeof(unsigned long long), cudaMemcpyDeviceToHost));
      if (pass == 1) mem_hash = hash_u64(h_mh);
      if (mem_err != 0) {
        std::printf("BEE_STRESS_JSON {\"device\":%d,\"bdf\":\"%s\",\"mode\":\"verify\",\"ok\":false,"
                    "\"mem_errors\":%llu}\n", dev, bdf, mem_err);
        return 2;
      }
    }
    const unsigned long long tc_hash = hash_floats(h_tc);
    const unsigned long long fp64_hash = hash_doubles(h_dc);
    std::printf("BEE_STRESS_JSON {\"device\":%d,\"bdf\":\"%s\",\"mode\":\"verify\",\"ok\":true,"
                "\"tc_hash\":\"%016llx\",\"fp64_hash\":\"%016llx\",\"mem_hash\":\"%016llx\","
                "\"mem_errors\":0,\"mem_mb\":%zu}\n",
                dev, bdf, tc_hash, fp64_hash, mem_hash, mem_bytes >> 20);
    return 0;
  }

  // ---- timed stress ----
  cudaStream_t st_tc = nullptr, st_mem = nullptr;
  CK(cudaStreamCreateWithFlags(&st_tc, cudaStreamNonBlocking));
  CK(cudaStreamCreateWithFlags(&st_mem, cudaStreamNonBlocking));
  const bool run_tc = (workload == "mix" || workload == "tc");
  const bool run_mem = (workload == "mix" || workload == "mem");
  const auto t0 = std::chrono::steady_clock::now();
  const auto t_end = t0 + std::chrono::duration_cast<std::chrono::steady_clock::duration>(
                              std::chrono::duration<double>(seconds));
  unsigned long long passes = 0, total_err = 0, rounds = 0;
  while (std::chrono::steady_clock::now() < t_end) {
    if (run_tc) {
      // Finite TC/FFMA/FP64/ALU chunks (no persistent kernel) so streams never starve.
      const int it = (workload == "mix") ? 8192 : 32768;
      k_tc_ffma_alu_fp64<<<tc_blocks, tc_threads, 0, st_tc>>>(nullptr, nullptr, it, nullptr);
    }
    if (run_mem) {
      const uint32_t pass = static_cast<uint32_t>(passes & 0x7fffffffu);
      k_mem_fill<<<mem_blocks, mem_threads, 0, st_mem>>>(d_buf, n4, pass, 0x51f15e5u);
      CK(cudaMemsetAsync(d_err, 0, sizeof(unsigned long long), st_mem));
      k_mem_check<<<mem_blocks, mem_threads, 0, st_mem>>>(d_buf, n4, pass, 0x51f15e5u, nullptr, d_err);
    }
    if (run_tc) CK(cudaStreamSynchronize(st_tc));
    if (run_mem) {
      CK(cudaStreamSynchronize(st_mem));
      unsigned long long e = 0;
      CK(cudaMemcpy(&e, d_err, sizeof(unsigned long long), cudaMemcpyDeviceToHost));
      total_err += e;
      ++passes;
      if (total_err != 0) break;
    }
    ++rounds;
    if (cudaGetLastError() != cudaSuccess) {
      std::fprintf(stderr, "CUDAERR in stress loop\n");
      return 1;
    }
  }
  double elapsed = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  (void)rounds;
  std::printf("BEE_STRESS_JSON {\"device\":%d,\"bdf\":\"%s\",\"mode\":\"stress\",\"workload\":\"%s\","
              "\"ok\":%s,\"seconds\":%.2f,\"mem_passes\":%llu,\"mem_errors\":%llu}\n",
              dev, bdf, workload.c_str(), (total_err == 0) ? "true" : "false", elapsed, passes, total_err);
  cudaStreamDestroy(st_tc); cudaStreamDestroy(st_mem);
  cudaFreeHost(h_stop); cudaFree(d_tc); cudaFree(d_dc); cudaFree(d_buf); cudaFree(d_mh); cudaFree(d_err);
  return total_err == 0 ? 0 : 2;
}
