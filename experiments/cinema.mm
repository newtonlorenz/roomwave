// Temporary process tap -> HDMI experiment. See cinema.md before using --live.
#import <Foundation/Foundation.h>
#import <CoreAudio/CoreAudio.h>
#import <CoreAudio/HostTime.h>
#import <CoreAudio/AudioHardwareTapping.h>
#import <CoreAudio/CATapDescription.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstring>
#include <stdexcept>
#include <string>
#include <unistd.h>
#include <vector>

using ID = AudioObjectID;
constexpr auto systemID = kAudioObjectSystemObject;
constexpr auto global = kAudioObjectPropertyScopeGlobal;
constexpr auto input = kAudioObjectPropertyScopeInput;
constexpr auto output = kAudioObjectPropertyScopeOutput;
using Labels = std::array<AudioChannelLabel, 6>;
using Format = AudioStreamBasicDescription;
static volatile sig_atomic_t interrupted = 0;
static void interrupt(int) { interrupted = 1; }

static void require(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

static void check(OSStatus error, const char* context) {
    if (error) throw std::runtime_error(std::string(context) + " (Core Audio " + std::to_string(error) + ")");
}

template<class T>
static T readValue(ID id, UInt32 selector, UInt32 scope = global, const pid_t* pid = nullptr) {
    AudioObjectPropertyAddress addr{selector, scope, kAudioObjectPropertyElementMain};
    T value{};
    UInt32 size = sizeof(value);
    check(AudioObjectGetPropertyData(id, &addr, pid ? sizeof(*pid) : 0, pid, &size, &value), "Read property");
    require(size == sizeof(value), "Incorrect property size");
    return value;
}

template<class T>
static std::vector<T> readList(ID id, UInt32 selector, UInt32 scope = global) {
    AudioObjectPropertyAddress addr{selector, scope, kAudioObjectPropertyElementMain};
    UInt32 size = 0;
    check(AudioObjectGetPropertyDataSize(id, &addr, 0, nullptr, &size), "Read size");
    require(size % sizeof(T) == 0, "Invalid property size");
    std::vector<T> values(size / sizeof(T));
    if (size) check(AudioObjectGetPropertyData(id, &addr, 0, nullptr, &size, values.data()), "Read list");
    require(size == values.size() * sizeof(T), "Property changed");
    return values;
}

static NSString* stringValue(ID id, UInt32 selector) {
    NSString* value = CFBridgingRelease(readValue<CFStringRef>(id, selector));
    require(value.length, "Empty name or UID");
    return value;
}

struct Pair { unsigned left, right; };
static Pair surrounds(const Labels& labels) {
    constexpr Labels standard = { kAudioChannelLabel_Left, kAudioChannelLabel_Right,
        kAudioChannelLabel_Center, kAudioChannelLabel_LFEScreen,
        kAudioChannelLabel_LeftSurround, kAudioChannelLabel_RightSurround };
    Labels sorted = labels;
    std::sort(sorted.begin(), sorted.end());
    require(sorted == standard, "Expected distinct L, R, C, LFE, Ls and Rs labels");
    Pair pair{};
    for (unsigned i = 0; i < labels.size(); ++i) {
        if (labels[i] == kAudioChannelLabel_LeftSurround) pair.left = i;
        if (labels[i] == kAudioChannelLabel_RightSurround) pair.right = i;
    }
    return pair;
}

static Labels layout(ID device) {
    auto bytes = readList<unsigned char>(device, kAudioDevicePropertyPreferredChannelLayout, output);
    require(bytes.size() >= offsetof(AudioChannelLayout, mChannelDescriptions) + 6 * sizeof(AudioChannelDescription),
            "Need an explicit six-channel layout");
    auto* layout = reinterpret_cast<const AudioChannelLayout*>(bytes.data());
    require(layout->mChannelLayoutTag == kAudioChannelLayoutTag_UseChannelDescriptions &&
            layout->mNumberChannelDescriptions == 6, "Need six explicit channel labels");
    Labels result{};
    for (unsigned i = 0; i < 6; ++i) result[i] = layout->mChannelDescriptions[i].mChannelLabel;
    return result;
}

static ID stream(ID device, UInt32 scope) {
    auto streams = readList<ID>(device, kAudioDevicePropertyStreams, scope);
    require(streams.size() == 1, "Expected exactly one stream in this direction");
    return streams.front();
}

static bool floatPCM(const Format& f, unsigned channels) {
    return f.mFormatID == kAudioFormatLinearPCM && f.mSampleRate == 48000 &&
        f.mChannelsPerFrame == channels && f.mBitsPerChannel == 32 &&
        (f.mFormatFlags & kAudioFormatFlagIsFloat) && !(f.mFormatFlags & kAudioFormatFlagIsBigEndian) &&
        f.mBytesPerFrame == sizeof(float) * ((f.mFormatFlags & kAudioFormatFlagIsNonInterleaved) ? 1 : channels);
}

static bool isHDMI(ID id) {
    return readValue<UInt32>(id, kAudioDevicePropertyTransportType) == kAudioDeviceTransportTypeHDMI;
}

static void validateHDMI(ID device, bool starting) {
    require(isHDMI(device) && readValue<UInt32>(device, kAudioDevicePropertyDeviceIsAlive), "HDMI unavailable");
    require(device != readValue<ID>(systemID, kAudioHardwarePropertyDefaultOutputDevice) &&
            device != readValue<ID>(systemID, kAudioHardwarePropertyDefaultSystemOutputDevice),
            "Refusing the default or system sound output");
    if (starting) require(!readValue<UInt32>(device, kAudioDevicePropertyDeviceIsRunningSomewhere), "HDMI in use");
    require(readList<ID>(device, kAudioDevicePropertyStreams, input).empty(), "HDMI has unrelated inputs");
    ID s = stream(device, output);
    auto f = readValue<Format>(s, kAudioStreamPropertyPhysicalFormat);
    require(f.mFormatID == kAudioFormatLinearPCM && f.mSampleRate == 48000 && f.mBitsPerChannel == 24 &&
            (f.mFormatFlags & kAudioFormatFlagIsSignedInteger) && f.mChannelsPerFrame == 6,
            "Expected six-channel 48 kHz 24-bit HDMI PCM");
    require(floatPCM(readValue<Format>(s, kAudioStreamPropertyVirtualFormat), 6), "Unexpected HDMI mix format");
}

static ID findHDMI(NSString* name) {
    ID found = 0;
    for (auto id : readList<ID>(systemID, kAudioHardwarePropertyDevices)) {
        if (!isHDMI(id)) continue;
        NSString* current = stringValue(id, kAudioObjectPropertyName);
        if (!name) {
            printf("%s: ", current.UTF8String);
            try {
                validateHDMI(id, true);
                auto pair = surrounds(layout(id));
                printf("48 kHz PCM24, Ls=%u Rs=%u (one-based)\n", pair.left + 1, pair.right + 1);
            } catch (const std::exception& e) { printf("%s\n", e.what()); }
        } else if ([current isEqualToString:name]) {
            require(!found, "Ambiguous HDMI name");
            found = id;
        }
    }
    require(!name || found, "No HDMI output with that exact name");
    return found;
}

// Both sides of the aggregate use the same callback. No disk, sockets, locks,
// allocations, property queries or extra sound queue on this thread.
template<unsigned N>
struct Channels {
    float* channel[N]{};
    unsigned stride = 0, frames = 0;
    bool bind(const AudioBufferList* list) {
        if (!list || (list->mNumberBuffers != 1 && list->mNumberBuffers != N)) return false;
        stride = N / list->mNumberBuffers;
        for (unsigned i = 0; i < list->mNumberBuffers; ++i) {
            const auto& b = list->mBuffers[i];
            unsigned size = stride * sizeof(float);
            if (!b.mData || b.mNumberChannels != stride || !b.mDataByteSize || b.mDataByteSize % size) return false;
            if (i && frames != b.mDataByteSize / size) return false;
            frames = b.mDataByteSize / size;
            for (unsigned k = 0; k < stride; ++k)
                channel[i * stride + k] = static_cast<float*>(b.mData) + k;
        }
        return true;
    }
};

static void silence(AudioBufferList* out) {
    if (!out) return;
    for (unsigned i = 0; i < out->mNumberBuffers; ++i) {
        auto& b = out->mBuffers[i];
        if (b.mData) std::memset(b.mData, 0, b.mDataByteSize);
    }
}

struct Router {
    Pair pair;
    bool live;
    std::atomic<bool> failed{false};
    uint64_t frames = 0, active = 0, callbacks = 0, timed = 0;
    long double tickSum = 0;
    bool route(const AudioBufferList* in, AudioBufferList* out) {
        Channels<2> src;
        Channels<6> dst;
        if (!src.bind(in) || !dst.bind(out) || src.frames != dst.frames) return false;
        for (unsigned i = 0; i < src.frames; ++i) {
            float l = src.channel[0][i * src.stride], r = src.channel[1][i * src.stride];
            if (!std::isfinite(l) || !std::isfinite(r)) return false;
            dst.channel[pair.left][i * dst.stride] = l;
            dst.channel[pair.right][i * dst.stride] = r;
            active += (l != 0 || r != 0);
        }
        frames += src.frames;
        ++callbacks;
        return true;
    }
};

static OSStatus render(ID, const AudioTimeStamp*, const AudioBufferList* in, const AudioTimeStamp* from,
                       AudioBufferList* out, const AudioTimeStamp* to, void* context) {
    auto& router = *static_cast<Router*>(context);
    silence(out);
    if (router.failed.load(std::memory_order_relaxed)) return noErr;
    if (!router.route(in, out)) {
        router.failed.store(true, std::memory_order_relaxed);
        silence(out);
        return noErr;
    }
    if (!router.live) silence(out);
    if (from && to && (from->mFlags & to->mFlags & kAudioTimeStampHostTimeValid) && to->mHostTime >= from->mHostTime) {
        router.tickSum += to->mHostTime - from->mHostTime;
        ++router.timed;
    }
    return noErr;
}

struct Session {
    ID tap = 0, aggregate = 0;
    AudioDeviceIOProcID proc = nullptr;
    bool running = false;
    bool close() {
        bool ok = true;
        if (running) ok &= AudioDeviceStop(aggregate, proc) == noErr;
        if (proc) ok &= AudioDeviceDestroyIOProcID(aggregate, proc) == noErr;
        if (aggregate) ok &= AudioHardwareDestroyAggregateDevice(aggregate) == noErr;
        if (tap) ok &= AudioHardwareDestroyProcessTap(tap) == noErr;
        running = false;
        proc = nullptr;
        aggregate = tap = 0;
        return ok;
    }
    ~Session() { if (!close()) fprintf(stderr, "Core Audio reported a cleanup failure\n"); }
};

static ID processID(pid_t pid) {
    return readValue<ID>(systemID, kAudioHardwarePropertyTranslatePIDToProcessObject, global, &pid);
}

static void validateAggregate(ID aggregate, ID device, ID tap) {
    require(readList<ID>(aggregate, kAudioAggregateDevicePropertyActiveSubDeviceList) == std::vector<ID>{device},
            "Unexpected physical devices in aggregate");
    NSArray* taps = CFBridgingRelease(readValue<CFArrayRef>(aggregate, kAudioAggregateDevicePropertyTapList));
    require(taps.count == 1 && [taps.firstObject isEqual:stringValue(tap, kAudioTapPropertyUID)],
            "Unexpected tap membership");
    require(floatPCM(readValue<Format>(stream(aggregate, input), kAudioStreamPropertyVirtualFormat), 2) &&
            floatPCM(readValue<Format>(stream(aggregate, output), kAudioStreamPropertyVirtualFormat), 6),
            "Need 48 kHz stereo input and six-channel output in the aggregate");
}

static void run(NSString* name, pid_t pid, unsigned seconds, bool live) {
    auto device = findHDMI(name);
    validateHDMI(device, true);
    auto labels = layout(device);
    Router router{surrounds(labels), live};
    auto source = processID(pid);
    require(source && readValue<UInt32>(source, kAudioProcessPropertyIsRunningOutput),
            "The selected PID must already be playing");
    Session session;
    auto description = [[CATapDescription alloc] initStereoMixdownOfProcesses:@[@(source)]];
    description.name = @"Roomwave Cinema";
    description.privateTap = YES;
    description.muteBehavior = CATapMutedWhenTapped;
    check(AudioHardwareCreateProcessTap(description, &session.tap), "Create process tap");
    NSString* uid = stringValue(device, kAudioDevicePropertyDeviceUID);
    NSString* tapUID = stringValue(session.tap, kAudioTapPropertyUID);
    NSDictionary* config = @{
        @kAudioAggregateDeviceNameKey: @"Roomwave Cinema",
        @kAudioAggregateDeviceUIDKey: [NSUUID UUID].UUIDString,
        @kAudioAggregateDeviceIsPrivateKey: @YES,
        @kAudioAggregateDeviceIsStackedKey: @NO,
        @kAudioAggregateDeviceMainSubDeviceKey: uid,
        @kAudioAggregateDeviceSubDeviceListKey: @[@{@kAudioSubDeviceUIDKey: uid}],
        @kAudioAggregateDeviceTapListKey: @[@{@kAudioSubTapUIDKey: tapUID,
                                              @kAudioSubTapDriftCompensationKey: @YES}]
    };
    check(AudioHardwareCreateAggregateDevice((__bridge CFDictionaryRef)config, &session.aggregate),
          "Create private aggregate");
    for (int attempt = 0; ; ++attempt) {
        try {
            validateAggregate(session.aggregate, device, session.tap);
            break;
        } catch (const std::exception&) {
            if (attempt >= 20 || interrupted) throw;
            usleep(25000);
        }
    }
    auto verify = [&]() {
        validateHDMI(device, false);
        require([uid isEqualToString:stringValue(device, kAudioDevicePropertyDeviceUID)] && layout(device) == labels,
                "HDMI identity or channel assignment changed");
        require(source == processID(pid), "Source exited or changed");
        validateAggregate(session.aggregate, device, session.tap);
        require(!router.failed.load(), "Invalid samples or callback format");
    };
    verify();
    require(!interrupted, "Interrupted");
    check(AudioDeviceCreateIOProcID(session.aggregate, render, &router, &session.proc), "Attach I/O");
    check(AudioDeviceStart(session.aggregate, session.proc), "Start I/O");
    session.running = true;
    printf("%s, surround slots %u/%u, %u frames per hardware block\n",
           live ? "LIVE" : "CHECK (output silent)", router.pair.left + 1, router.pair.right + 1,
           readValue<UInt32>(device, kAudioDevicePropertyBufferFrameSize));
    fflush(stdout);
    const auto deadline = NSProcessInfo.processInfo.systemUptime + seconds;
    while (!interrupted && NSProcessInfo.processInfo.systemUptime < deadline) {
        @autoreleasepool { verify(); }
        usleep(50000);
    }
    require(session.close(), "Core Audio cleanup failed");
    require(!router.failed.load() && router.callbacks > 0, "No valid I/O");
    printf("%llu callbacks, %llu frames, %llu non-silent input frames", router.callbacks, router.frames, router.active);
    if (router.timed) {
        double ms = AudioConvertHostTimeToNanos(uint64_t(router.tickSum / router.timed)) / 1e6;
        printf(", mean HAL input/output timestamp difference %.2f ms", ms);
    }
    puts("");
}

static unsigned number(const char* value, unsigned limit) {
    char* end = nullptr;
    auto n = strtol(value, &end, 10);
    require(!*end && n > 0 && n <= limit, "Expected a positive PID and 1 to 300 seconds");
    return unsigned(n);
}

#ifndef ROOMWAVE_CINEMA_TEST
int main(int argc, char** argv) {
    @autoreleasepool {
        try {
            signal(SIGINT, interrupt);
            signal(SIGTERM, interrupt);
            if (argc == 2 && !strcmp(argv[1], "--list")) findHDMI(nil);
            else if (argc == 5 && (!strcmp(argv[1], "--check") || !strcmp(argv[1], "--live"))) {
                NSString* name = [NSString stringWithUTF8String:argv[2]];
                require(name.length, "Specify an exact device name");
                run(name, number(argv[3], INT_MAX), number(argv[4], 300), !strcmp(argv[1], "--live"));
            } else throw std::runtime_error("Usage: roomwave-cinema --list | (--check|--live) 'HDMI name' PID SECONDS");
        } catch (const std::exception& e) {
            fprintf(stderr, "%s\n", e.what());
            return 1;
        }
    }
    return 0;
}
#endif
