import 'dart:ui';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:syncfusion_flutter_pdf/pdf.dart';

import 'package:moneymanagement/meesho_label_parser.dart';

void main() {
  test('imports Meesho sub-order label with XXXL size', () {
    final pdf = PdfDocument();
    final page = pdf.pages.add();
    final lines = <String>[
      'Customer Address',
      'Archana B',
      'If undelivered, return to:',
      'SEESTYLE',
      'Product Details',
      'SKU',
      'Size',
      'Qty',
      'Color',
      'Order No.',
      'MC-1108 - 2 - BLUE',
      'XXXL',
      '1',
      'NA',
      '366830286863382080_1',
      'TAX INVOICE',
    ];
    var y = 10.0;
    for (final line in lines) {
      page.graphics.drawString(
        line,
        PdfStandardFont(PdfFontFamily.helvetica, 9),
        bounds: Rect.fromLTWH(10, y, 570, 14),
      );
      y += 16;
    }
    final bytes = Uint8List.fromList(pdf.saveSync());
    pdf.dispose();

    final rows = MeeshoLabelParser.parse(bytes);
    expect(rows, hasLength(1));
    expect(rows.single['SKU / Product'], 'MC-1108 - 2 - BLUE');
    expect(rows.single['Size'], 'XXXL');
    expect(rows.single['Order ID'], '366830286863382080');
    expect(rows.single['Orders Qty'], '1');
  });
}
