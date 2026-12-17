# Core Proto

## Overview
Generated Dart Protocol Buffers message definitions and descriptor metadata (`tupilingo.pb.dart`, `tupilingo.pbenum.dart`, `tupilingo.pbjson.dart`) used for binary serialization of user profile, lesson progress, and quiz payloads.

## Interface
- `UserProfileMessage` (`tupilingo.pb.dart`): Generated `$pb.GeneratedMessage` for user profile state.
- `UserLessonProgressMessage` (`tupilingo.pb.dart`): Generated `$pb.GeneratedMessage` for lesson progress records.
- `QuizItemMessage` (`tupilingo.pb.dart`): Generated `$pb.GeneratedMessage` for individual quiz items.
- `QuizBlockMessage` (`tupilingo.pb.dart`): Generated `$pb.GeneratedMessage` for grouped quiz blocks.
- Descriptor JSON constants (`tupilingo.pbjson.dart`): `UserProfileMessage$json`, `UserLessonProgressMessage$json`, `QuizItemMessage$json`, `QuizBlockMessage$json`.

## Invariants
- Generated files; do not hand-edit field tags or descriptors outside of `protoc` regeneration.
- Compatible with `PinnedHttpClient.getProtobuf<T>` callers expecting `$pb.GeneratedMessage` types.

## Side Effects
- Pure data-model definitions; no I/O or runtime side effects beyond lazy `BuilderInfo` initialization.

## Verification
- Run: `flutter analyze lib/core/proto/`
