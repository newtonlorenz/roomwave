// Hardware-free tests. This compiles the very same callback as the CLI.
#define ROOMWAVE_CINEMA_TEST
#include "cinema.mm"

template<unsigned N>
struct Fixture {
    // Core Audio's AudioBufferList ends with a variable-length array.
    alignas(AudioBufferList) unsigned char storage[offsetof(AudioBufferList, mBuffers) + N * sizeof(AudioBuffer)]{};
    std::array<float, 480 * N> data{};
    AudioBufferList* list = reinterpret_cast<AudioBufferList*>(storage);
    Channels<N> view;
    explicit Fixture(bool planar) {
        data.fill(1);
        list->mNumberBuffers = planar ? N : 1;
        unsigned width = planar ? 1 : N;
        for (unsigned i = 0; i < list->mNumberBuffers; ++i)
            list->mBuffers[i] = {width, UInt32(480 * width * sizeof(float)), data.data() + i * 480 * width};
        require(view.bind(list), "Test buffer failed validation");
    }
    float& at(unsigned frame, unsigned channel) {
        return view.channel[channel][view.stride * frame];
    }
    bool silent() const {
        return std::all_of(data.begin(), data.end(), [](float x){ return x == 0; });
    }
};

static void checkRoute(bool planarIn, bool planarOut, Labels labels) {
    auto pair = surrounds(labels);
    Router router{pair, true};
    Fixture<2> in(planarIn);
    Fixture<6> out(planarOut);
    for (unsigned i = 0; i < 480; ++i) {
        in.at(i, 0) = (int(i) - 240) / 8388608.0f;
        in.at(i, 1) = ((i & 1) ? 8388607 : -8388608) / 8388608.0f;
    }
    auto invoke = [&]() {
        render(0, nullptr, in.list, nullptr, out.list, nullptr, &router);
    };
    invoke();
    require(!router.failed && router.frames == 480 && router.active == 480, "Unexpected input counts");
    for (unsigned i = 0; i < 480; ++i) {
        for (unsigned c = 0; c < 6; ++c) {
            float expected = labels[c] == kAudioChannelLabel_LeftSurround ? in.at(i, 0) :
                             labels[c] == kAudioChannelLabel_RightSurround ? in.at(i, 1) : 0;
            require(out.at(i, c) == expected, "Channel leakage, swap or precision loss");
        }
    }
    router.live = false;
    invoke();
    require(!router.failed && out.silent(), "Check mode sent sound");
    router.live = true;
    in.at(239, 0) = NAN;
    invoke();
    require(router.failed && out.silent(), "Invalid sample was not silenced");
    in.at(239, 0) = 0;
    invoke();
    require(out.silent(), "Error was not latched");
}

int main() {
    for (bool src : {true, false})
        for (bool dst : {true, false})
            for (Labels layout : {Labels{1, 2, 4, 3, 5, 6}, Labels{6, 3, 2, 1, 5, 4}})
                checkRoute(src, dst, layout);
    bool rejected = false;
    try { surrounds({1, 2, 3, 4, 5, 5}); } catch (const std::runtime_error&) { rejected = true; }
    require(rejected, "Duplicate surround labels accepted");
    Fixture<2> in(false);
    Fixture<6> out(false);
    Router router{{4, 5}, true};
    in.list->mBuffers[0].mDataByteSize -= 2 * sizeof(float);
    render(0, nullptr, in.list, nullptr, out.list, nullptr, &router);
    require(router.failed && out.silent(), "Unequal frame count accepted");
    Format f{48000, kAudioFormatLinearPCM, kAudioFormatFlagsNativeFloatPacked, 24, 1, 24, 6, 32, 0};
    require(floatPCM(f, 6) && !floatPCM(f, 2), "Virtual width check failed");
    f.mSampleRate = 44100;
    require(!floatPCM(f, 6), "Unintended sample rate conversion");
    puts("PASS: routing, 24-bit precision, channel isolation, silence and rejection checks");
}
