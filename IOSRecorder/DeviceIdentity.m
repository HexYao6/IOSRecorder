#import "DeviceIdentity.h"
#import <unistd.h>

NSString *IORecorderBundleIdentifier(void) {
    NSString *bundle = [NSBundle mainBundle].bundleIdentifier;
    return bundle.length > 0 ? bundle : @"unknown";
}

NSString *IORecorderProcessName(void) {
    NSString *name = [NSProcessInfo processInfo].processName;
    return name.length > 0 ? name : @"unknown";
}

NSString *IORecorderSystemVersion(void) {
    NSOperatingSystemVersion version = [NSProcessInfo processInfo].operatingSystemVersion;
    return [NSString stringWithFormat:@"%ld.%ld.%ld",
            (long)version.majorVersion, (long)version.minorVersion, (long)version.patchVersion];
}

pid_t IORecorderProcessID(void) {
    return getpid();
}
