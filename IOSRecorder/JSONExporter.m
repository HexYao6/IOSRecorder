#import "JSONExporter.h"
#import "ScreenInfo.h"

@implementation JSONExporter

+ (NSDictionary *)exportDocumentWithSessionID:(NSString *)sessionID actions:(NSArray *)actions {
    NSMutableDictionary *document = [NSMutableDictionary dictionary];
    document[@"session_id"] = sessionID ?: @"";
    document[@"actions"] = actions ?: @[];
    NSDictionary *screen = IORecorderScreenInfo();
    if (screen.count > 0) {
        document[@"screen"] = screen;
    }
    return [document copy];
}

@end
