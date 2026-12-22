import 'dart:typed_data';
import 'package:syncfusion_flutter_pdf/pdf.dart';

/// Meesho labels contain shipping and tax-invoice content on one page.
/// Only the Product Details label table creates order rows.
class MeeshoLabelParser {
  static String _first(RegExp pattern, String text, [int group = 1]) {
    final match = pattern.firstMatch(text);
    if (match == null) return '';
    // Some callers pass a whole-match regex without a capture group
    // (for example, the six-digit pincode lookup).
    final selectedGroup = group <= match.groupCount ? group : 0;
    return match.group(selectedGroup)?.trim() ?? '';
  }

  static String _dateToIso(String value) {
    final match = RegExp(r'^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$')
        .firstMatch(value.trim());
    if (match == null) return value.trim();
    return '${match.group(3)}-${match.group(2)!.padLeft(2, '0')}-${match.group(1)!.padLeft(2, '0')}';
  }

  // Meesho uses both numeric sizes (3XL) and alphabetic aliases (XXXL).
  static final RegExp _sizePattern = RegExp(
    r'^(Free\s+Size|One\s+Size|XS|S|M|L|XL|XXL|XXXL|3XL|4XL|5XL)$',
    caseSensitive: false,
  );

  static String _clean(String value) =>
      value.replaceAll(RegExp(r'\s+'), ' ').trim();

  static List<Map<String, dynamic>> parse(Uint8List bytes) {
    if (bytes.isEmpty) throw const FormatException('The selected PDF is empty.');
    final document = PdfDocument(inputBytes: bytes);
    final output = <Map<String, dynamic>>[];
    try {
      final pageCount = document.pages.count;
      if (pageCount <= 0) {
        throw const FormatException('The PDF does not contain readable pages.');
      }
      final extractor = PdfTextExtractor(document);
      for (var pageIndex = 0; pageIndex < pageCount; pageIndex++) {
        String pageText;
        try {
          // Syncfusion's endPageIndex is inclusive; keep it within the page count.
          pageText = extractor.extractText(
            startPageIndex: pageIndex,
            endPageIndex: pageIndex,
          );
        } catch (_) {
          continue;
        }
        final lower = pageText.toLowerCase();
        if (!lower.contains('product details') ||
            !RegExp(r'order\s+no\.?', caseSensitive: false).hasMatch(pageText)) {
          continue;
        }

        // Meesho's PDF text extractor often emits each table column as a
        // separate line: SKU / Size / Qty / Color / Order No. followed by
        // five value lines. SKU values may themselves contain spaces.
        final lines = pageText
            .split(RegExp(r'\r?\n'))
            .map((line) => line.trim())
            .where((line) => line.isNotEmpty)
            .toList();
        final headerStart = lines.indexWhere(
          (line) => line.toLowerCase() == 'product details',
        );
        final orderHeader = lines.indexWhere(
          (line) => RegExp(r'^order\s+no\.?$', caseSensitive: false).hasMatch(line),
          headerStart < 0 ? 0 : headerStart,
        );
        final skuRows = <Map<String, String>>[];

        if (orderHeader >= 0) {
          var cursor = orderHeader + 1;
          while (cursor + 4 < lines.length) {
            if (lines[cursor].toLowerCase().contains('tax invoice')) break;
            final sku = lines[cursor];
            final size = lines[cursor + 1];
            final qty = lines[cursor + 2];
            final color = lines[cursor + 3];
            final rowOrder = lines[cursor + 4];
            final validSize = _sizePattern.hasMatch(size);
            final validOrder = RegExp(r'^\d{12,}(?:_\d+)?$').hasMatch(rowOrder);
            if (sku.isNotEmpty && validSize &&
                RegExp(r'^\d+$').hasMatch(qty) && validOrder) {
              skuRows.add({
                'sku': sku,
                'size': size,
                'qty': qty,
                'color': color,
                'order': rowOrder,
              });
              cursor += 5;
            } else {
              cursor++;
            }
          }
        }

        // Fallback for PDF extractors that keep the complete product row
        // on one line rather than emitting individual column lines.
        if (skuRows.isEmpty) {
          final compact = _clean(pageText);
          final tableStart = compact.toLowerCase().indexOf('product details');
          final invoiceStart = compact.toLowerCase().indexOf('tax invoice', tableStart);
          if (tableStart >= 0) {
            final table = compact.substring(
              tableStart,
              invoiceStart > tableStart ? invoiceStart : compact.length,
            );
            final rowPattern = RegExp(
              r'(.+?)\s+(Free\s+Size|One\s+Size|XS|S|M|L|XL|XXL|XXXL|3XL|4XL|5XL)\s+'
              r'(\d+)\s+([A-Za-z][A-Za-z0-9 &/()._-]{0,25}|[-—])\s+'
              r'(\d{12,}(?:_\d+)?)',
              caseSensitive: false,
            );
            for (final match in rowPattern.allMatches(table)) {
              skuRows.add({
                'sku': match.group(1)!.trim(),
                'size': match.group(2)!.trim(),
                'qty': match.group(3)!.trim(),
                'color': match.group(4)!.trim(),
                'order': match.group(5)!.trim(),
              });
            }
          }
        }
        if (skuRows.isEmpty) continue;

        final customerBlock = _first(
          RegExp(r'Customer Address\s+([\s\S]*?)\s+If undelivered', caseSensitive: false),
          pageText,
        );
        final customerLines = customerBlock
            .split(RegExp(r'\r?\n'))
            .map((line) => line.trim())
            .where((line) => line.isNotEmpty)
            .toList();
        final customer = customerLines.isEmpty ? '' : customerLines.first;
        final pincode = _first(RegExp(r'\b[1-9]\d{5}\b'), customerBlock);

        final firm = _first(
          RegExp(r'If undelivered,\s*return to:\s*([A-Za-z][A-Za-z0-9 &.-]*)', caseSensitive: false),
          pageText,
        );
        final orderId = _first(
          RegExp(r'Purchase Order No\.?\s*([0-9]+)', caseSensitive: false),
          pageText,
        );
        final invoiceNo = _first(
          RegExp(r'Invoice No\.?\s*([A-Za-z0-9-]+)', caseSensitive: false),
          pageText,
        );
        final orderDate = _dateToIso(_first(
          RegExp(r'Order Date\s*(\d{1,2}[./-]\d{1,2}[./-]\d{4})', caseSensitive: false),
          pageText,
        ));
        final courierMatch = RegExp(
          r'\b(Delhivery|Shadowfax|Xpressbees|Ecom\s*Express|Ekart|DTDC|Blue\s*Dart)\b',
          caseSensitive: false,
        ).firstMatch(pageText);
        final courier = courierMatch?.group(1) ?? '';
        final trackingCandidates = RegExp(r'\b(?:[A-Z]{1,5}[A-Z0-9]{8,}|[0-9]{12,})\b')
            .allMatches(pageText.toUpperCase())
            .map((m) => m.group(0)!)
            .where((value) => value != orderId && !value.startsWith('24DQP'))
            .toList();
        final tracking = trackingCandidates.isEmpty ? '' : trackingCandidates.first;

        final totalSection = RegExp(
          r'\bTotal\b([\s\S]*?)(?:Tax is not payable|$)',
          caseSensitive: false,
        ).firstMatch(pageText)?.group(1) ?? '';
        final amounts = RegExp(r'Rs\.?\s*([0-9,]+(?:\.[0-9]{1,2})?)', caseSensitive: false)
            .allMatches(totalSection)
            .map((m) => m.group(1)!.replaceAll(',', ''))
            .toList();
        final totalAmount = amounts.isEmpty ? '' : amounts.last;
        final paymentMode = RegExp(r'\bCOD\b', caseSensitive: false).hasMatch(pageText)
            ? 'COD'
            : 'Prepaid';
        final description = _first(
          RegExp(r'Description\s+([\s\S]*?)\s+HSN\b', caseSensitive: false),
          pageText,
        );

        for (final row in skuRows) {
          final sku = row['sku']!.trim();
          final size = _clean(row['size']!);
          final qty = int.tryParse(row['qty']!) ?? 1;
          final color = _clean(row['color']!);
          final rowOrder = row['order']!.trim();
          final baseOrder = orderId.isNotEmpty
              ? orderId
              : rowOrder.replaceFirst(RegExp(r'_\d+$'), '');
          output.add({
            'Date': orderDate,
            'Platform': 'Meesho',
            'Firm / Account': firm,
            'Order ID': baseOrder,
            'SKU / Product': sku,
            // Meesho label has a seller/store name but no distinct product-brand field.
            'Brand': firm,
            'Size': size,
            'Color': color,
            'Orders Qty': qty.toString(),
            'Gross Order Value': totalAmount,
            'Delivered Qty': '',
            'Delivered Sales': '',
            'Commission / Fees': '',
            'Shipping Fees': '',
            'Other Deductions': '',
            'Courier': courier,
            'AWB / Tracking No.': tracking,
            'Customer': customer,
            'Pincode': pincode,
            'Payment Mode': paymentMode,
            'Source PDF': 'Meesho PDF',
            'PDF Page': (pageIndex + 1).toString(),
            'Invoice No.': invoiceNo,
            'Product Description': description,
            'Label ID': 'MEESHO-$baseOrder-PAGE-${pageIndex + 1}',
          });
        }
      }
    } finally {
      document.dispose();
    }
    return output;
  }
}
