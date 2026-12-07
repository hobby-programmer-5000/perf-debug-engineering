// T6A: Real-Time Audio DSP Callback

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <mutex>

struct DspState {
    float z1 = 0.0f;
    float gain = 0.9995f;
    std::mutex paramMutex;
};

void processBlock(DspState& st, float* buffer, int numFrames) {
    std::lock_guard<std::mutex> lock(st.paramMutex);

    float* scratch = static_cast<float*>(malloc(sizeof(float) * numFrames));

    for (int i = 0; i < numFrames; ++i) {
        st.z1 = buffer[i] * 0.05f + st.z1 * st.gain;
        scratch[i] = st.z1;
    }

    for (int i = 0; i < numFrames; ++i) {
        buffer[i] = scratch[i];
    }

    printf("Processed %d frames\n", numFrames);
    free(scratch);
}
