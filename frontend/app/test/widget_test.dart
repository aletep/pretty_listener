import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pretty_listener/widgets/common.dart';

void main() {
  testWidgets('empty state exposes its content and action', (tester) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: EmptyState(
            icon: Icons.notes_rounded,
            title: 'No transcript yet',
            body: 'Start a recording to create one.',
            action: FilledButton(onPressed: () {}, child: const Text('Record')),
          ),
        ),
      ),
    );

    expect(find.text('No transcript yet'), findsOneWidget);
    expect(find.text('Start a recording to create one.'), findsOneWidget);
    expect(find.byIcon(Icons.notes_rounded), findsOneWidget);
    expect(find.widgetWithText(FilledButton, 'Record'), findsOneWidget);
  });
}
