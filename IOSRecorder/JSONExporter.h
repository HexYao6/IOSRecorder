#import <Foundation/Foundation.h>

@interface JSONExporter : NSObject

+ (NSDictionary *)exportDocumentWithSessionID:(NSString *)sessionID actions:(NSArray *)actions;

@end
