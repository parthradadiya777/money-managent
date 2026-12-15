import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:excel/excel.dart';
import 'package:file_saver/file_saver.dart';
import 'package:syncfusion_flutter_pdf/pdf.dart';
import 'cloud_sync.dart';

class PartnershipLedgerPage extends StatefulWidget {
  final String token;
  final bool isAdmin;
  final String? tenantId;
  const PartnershipLedgerPage({super.key, required this.token, required this.isAdmin, this.tenantId});
  @override
  State<PartnershipLedgerPage> createState() => _PartnershipLedgerPageState();
}

class _PartnershipLedgerPageState extends State<PartnershipLedgerPage> {
  late final CloudSyncService api = CloudSyncService(token: widget.token);
  List<Map<String, dynamic>> items = [];
  bool loading = true;
  String? error;
  final Set<String> expandedPartnerships = {};
  final Map<String, Map<String, dynamic>> ledgerCache = {};

  @override
  void initState() { super.initState(); _load(); }

  Future<void> _load() async {
    setState(() { loading = true; error = null; });
    try {
      items = await api.listPartnerships().timeout(
        const Duration(seconds: 20),
        onTimeout: () => throw Exception('Partnership API response timed out. Please refresh and try again.'),
      );
    } catch (e) {
      error = e.toString().replaceFirst('Exception: ', '');
    } finally {
      if (mounted) setState(() { loading = false; });
    }
  }

  Future<void> _create() async {
    final partners = await api.listPartners();
    if (!mounted) return;
    if (partners.length < 2) {
      ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Create at least two active partners first.')));
      return;
    }
    final name = TextEditingController();
    final business = TextEditingController();
    final shareA = TextEditingController(text: '60');
    final shareB = TextEditingController(text: '40');
    String? a = partners[0]['tenant_id'].toString();
    String? b = partners[1]['tenant_id'].toString();
    final ok = await showDialog<bool>(context: context, builder: (ctx) => StatefulBuilder(
      builder: (ctx, refresh) => AlertDialog(
        title: const Text('Create Partnership Ledger'),
        content: SizedBox(width: 480, child: SingleChildScrollView(child: Column(mainAxisSize: MainAxisSize.min, children: [
          TextField(controller: name, decoration: const InputDecoration(labelText: 'Partnership name')),
          const SizedBox(height: 14),
          TextField(controller: business, decoration: const InputDecoration(labelText: 'Business / brand')),
          const SizedBox(height: 14),
          DropdownButtonFormField<String>(value: a, decoration: const InputDecoration(labelText: 'Partner 1'),
            items: partners.map((p) => DropdownMenuItem(value: p['tenant_id'].toString(), child: Text(p['name'].toString()))).toList(),
            onChanged: (v) => refresh(() => a = v)),
          const SizedBox(height: 12),
          TextField(controller: shareA, keyboardType: const TextInputType.numberWithOptions(decimal: true), decoration: const InputDecoration(labelText: 'Partner 1 share %')),
          const SizedBox(height: 14),
          DropdownButtonFormField<String>(value: b, decoration: const InputDecoration(labelText: 'Partner 2'),
            items: partners.map((p) => DropdownMenuItem(value: p['tenant_id'].toString(), child: Text(p['name'].toString()))).toList(),
            onChanged: (v) => refresh(() => b = v)),
          const SizedBox(height: 12),
          TextField(controller: shareB, keyboardType: const TextInputType.numberWithOptions(decimal: true), decoration: const InputDecoration(labelText: 'Partner 2 share %')),
          const SizedBox(height: 14),
          const Text('Share percentages must total 100%.', style: TextStyle(color: Colors.black54)),
        ]))),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Create')),
        ],
      ),
    ));
    if (ok == true) {
      final x = double.tryParse(shareA.text.trim());
      final y = double.tryParse(shareB.text.trim());
      if (a == null || b == null || a == b || x == null || y == null || (x + y - 100).abs() > .001 || name.text.trim().isEmpty || business.text.trim().isEmpty) {
        ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Select two different partners and enter shares totalling 100%.')));
      } else {
        try {
          await api.createPartnership({'name': name.text.trim(), 'business_name': business.text.trim(),
            'members': [{'tenant_id': a, 'share_percent': x}, {'tenant_id': b, 'share_percent': y}]});
          await _load();
        } catch (e) {
          ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Could not create partnership: ' + e.toString())));
        }
      }
    }
    name.dispose(); business.dispose(); shareA.dispose(); shareB.dispose();
  }

  Future<void> _pickLedgerDate(BuildContext dialogContext, TextEditingController controller) async {
    final current = DateTime.tryParse(controller.text) ?? DateTime.now();
    final picked = await showDatePicker(
      context: dialogContext,
      initialDate: current,
      firstDate: DateTime(2000),
      lastDate: DateTime(2100),
      helpText: 'Select date',
    );
    if (picked != null) {
      controller.text = '${picked.year.toString().padLeft(4, '0')}-${picked.month.toString().padLeft(2, '0')}-${picked.day.toString().padLeft(2, '0')}';
    }
  }

  Future<void> _addExpense(Map<String, dynamic> p, List<Map<String, dynamic>> members) async {
    final description = TextEditingController();
    final amount = TextEditingController();
    final date = TextEditingController(text: DateTime.now().toIso8601String().substring(0, 10));
    String? payer = widget.tenantId ?? members.first['tenant_id'].toString();
    final ok = await showDialog<bool>(context: context, builder: (ctx) => StatefulBuilder(builder: (ctx, refresh) => AlertDialog(
      title: const Text('Add shared expense'),
      content: Column(mainAxisSize: MainAxisSize.min, children: [
        Align(alignment: Alignment.centerLeft, child: Text('Business: ${p['business_name'] ?? ''}', style: const TextStyle(fontSize: 12, color: Colors.black54))),
        const SizedBox(height: 10),
        TextField(controller: description, decoration: const InputDecoration(labelText: 'Expense description')),
        const SizedBox(height: 10),
        TextField(controller: amount, keyboardType: const TextInputType.numberWithOptions(decimal: true), decoration: const InputDecoration(labelText: 'Total amount ₹')),
        const SizedBox(height: 10),
        TextField(controller: date, readOnly: true, onTap: () => _pickLedgerDate(ctx, date), decoration: const InputDecoration(labelText: 'Date', suffixIcon: Icon(Icons.calendar_month))),
        const SizedBox(height: 10),
        DropdownButtonFormField<String>(value: payer, decoration: const InputDecoration(labelText: 'Paid by'),
          items: members.map((m) => DropdownMenuItem(value: m['tenant_id'].toString(), child: Text(m['partner_name'].toString()))).toList(),
          onChanged: widget.isAdmin ? (v) => refresh(() => payer = v) : null),
      ]),
      actions: [TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
        FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Save expense'))],
    )));
    if (ok == true) {
      try {
        await api.addPartnershipExpense(p['partnership_id'].toString(), {
          'description': description.text.trim(), 'amount': double.parse(amount.text.trim()),
          'date': date.text.trim(), 'business_name': p['business_name'], 'paid_by_tenant_id': payer,
        });
        await _load();
        if (mounted) ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Shared expense saved.')));
      } catch (e) { if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Expense failed: ' + e.toString()))); }
    }
    description.dispose(); amount.dispose(); date.dispose();
  }

  Future<void> _addSettlement(Map<String, dynamic> p, List<Map<String, dynamic>> members) async {
    final amount = TextEditingController();
    final date = TextEditingController(text: DateTime.now().toIso8601String().substring(0, 10));
    final notes = TextEditingController();
    // Positive balance means this partner should receive money; negative means they owe.
    final debtor = members.where((m) => (m['net_balance'] as num? ?? 0) < 0).toList()
      ..sort((a, b) => ((a['net_balance'] as num?) ?? 0).compareTo((b['net_balance'] as num?) ?? 0));
    final creditor = members.where((m) => (m['net_balance'] as num? ?? 0) > 0).toList()
      ..sort((a, b) => ((b['net_balance'] as num?) ?? 0).compareTo((a['net_balance'] as num?) ?? 0));
    final defaultFrom = widget.isAdmin && debtor.isNotEmpty
      ? debtor.first['tenant_id'].toString()
      : (widget.tenantId ?? members.first['tenant_id'].toString());
    final defaultTo = widget.isAdmin && creditor.isNotEmpty
      ? creditor.first['tenant_id'].toString()
      : members.firstWhere((m) => m['tenant_id'].toString() != defaultFrom)['tenant_id'].toString();
    String? from = defaultFrom;
    String? to = defaultTo;
    if (widget.isAdmin && debtor.isNotEmpty && creditor.isNotEmpty) {
      final suggested = ((debtor.first['net_balance'] as num).abs())
        .clamp(0, (creditor.first['net_balance'] as num).abs()).toDouble();
      if (suggested > 0) amount.text = suggested.toStringAsFixed(2);
    }
    final ok = await showDialog<bool>(context: context, builder: (ctx) => StatefulBuilder(builder: (ctx, refresh) => AlertDialog(
      title: const Text('Record partner settlement'),
      content: Column(mainAxisSize: MainAxisSize.min, children: [
        DropdownButtonFormField<String>(value: from, decoration: const InputDecoration(labelText: 'Paid by partner'),
          items: members.map((m) => DropdownMenuItem(value: m['tenant_id'].toString(), child: Text(m['partner_name'].toString()))).toList(),
          onChanged: widget.isAdmin ? (v) => refresh(() { from = v; if (to == from) to = members.firstWhere((m) => m['tenant_id'].toString() != from)['tenant_id'].toString(); }) : null),
        DropdownButtonFormField<String>(value: to, decoration: const InputDecoration(labelText: 'Paid to partner'),
          items: members.where((m) => m['tenant_id'].toString() != from).map((m) => DropdownMenuItem(value: m['tenant_id'].toString(), child: Text(m['partner_name'].toString()))).toList(),
          onChanged: (v) => refresh(() => to = v)),
        TextField(controller: amount, keyboardType: const TextInputType.numberWithOptions(decimal: true), decoration: const InputDecoration(labelText: 'Amount ₹')),
        TextField(controller: date, readOnly: true, onTap: () => _pickLedgerDate(ctx, date), decoration: const InputDecoration(labelText: 'Date', suffixIcon: Icon(Icons.calendar_month))),
        TextField(controller: notes, decoration: const InputDecoration(labelText: 'Notes')),
      ]),
      actions: [TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
        FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Save settlement'))],
    )));
    if (ok == true) {
      try {
        await api.addPartnershipSettlement(p['partnership_id'].toString(), {
          'from_tenant_id': from, 'to_tenant_id': to, 'amount': double.parse(amount.text.trim()),
          'date': date.text.trim(), 'notes': notes.text.trim(),
        });
        await _load();
        if (mounted) ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Partner settlement saved.')));
      } catch (e) { if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Settlement failed: ' + e.toString()))); }
    }
    amount.dispose(); date.dispose(); notes.dispose();
  }

  Future<void> _deleteEntry(String partnershipId, String entryId, bool isExpense) async {
    final ok = await showDialog<bool>(context: context, builder: (ctx) => AlertDialog(
      title: const Text('Confirm delete'),
      content: const Text('This entry will be removed and partner balances will be recalculated. Continue?'),
      actions: [TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
        FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Delete'))],
    ));
    if (ok != true) return;
    try {
      if (isExpense) {
        await api.deletePartnershipExpense(partnershipId, entryId);
      } else {
        await api.deletePartnershipSettlement(partnershipId, entryId);
      }
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Entry deleted.')));
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Delete failed: $e')));
    }
  }

  Future<void> _editExpense(Map<String, dynamic> partnership, Map<String, dynamic> entry) async {
    final description = TextEditingController(text: entry['description'].toString());
    final amount = TextEditingController(text: entry['amount'].toString());
    final date = TextEditingController(text: entry['date'].toString());
    final ok = await showDialog<bool>(context: context, builder: (ctx) => AlertDialog(
      title: const Text('Edit expense'),
      content: Column(mainAxisSize: MainAxisSize.min, children: [
        TextField(controller: description, decoration: const InputDecoration(labelText: 'Description')),
        TextField(controller: amount, keyboardType: const TextInputType.numberWithOptions(decimal: true), decoration: const InputDecoration(labelText: 'Amount ₹')),
        TextField(controller: date, readOnly: true, onTap: () => _pickLedgerDate(ctx, date), decoration: const InputDecoration(labelText: 'Date', suffixIcon: Icon(Icons.calendar_month))),
      ]),
      actions: [TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
        FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Save'))],
    ));
    if (ok == true) {
      try {
        await api.updatePartnershipExpense(partnership['partnership_id'].toString(), entry['id'].toString(),
          {'description': description.text.trim(), 'amount': double.parse(amount.text), 'date': date.text});
        if (mounted) ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Expense updated.')));
      } catch (e) { if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Update failed: $e'))); }
    }
    description.dispose(); amount.dispose(); date.dispose();
  }

  Future<void> _exportLedgerExcel(Map<String, dynamic> ledger, List<Map<String, dynamic>> expenses, List<Map<String, dynamic>> settlements) async {
    try {
      final book = Excel.createExcel();
      book.rename('Sheet1', 'Partnership Ledger');
      final sheet = book['Partnership Ledger'];
      final navy = ExcelColor.fromHexString('#16233D');
      final gold = ExcelColor.fromHexString('#D6A52A');
      final pale = ExcelColor.fromHexString('#FFF5D9');
      final white = ExcelColor.fromHexString('#FFFFFF');
      final grey = ExcelColor.fromHexString('#475467');
      final titleStyle = CellStyle(bold: true, fontSize: 16, fontColorHex: white, backgroundColorHex: navy, verticalAlign: VerticalAlign.Center);
      final sectionStyle = CellStyle(bold: true, fontSize: 11, fontColorHex: navy, backgroundColorHex: pale);
      final headerStyle = CellStyle(bold: true, fontColorHex: white, backgroundColorHex: navy, textWrapping: TextWrapping.WrapText, verticalAlign: VerticalAlign.Center);
      final normalStyle = CellStyle(fontSize: 10, fontColorHex: grey, verticalAlign: VerticalAlign.Center);
      final amountStyle = CellStyle(fontSize: 10, bold: true, horizontalAlign: HorizontalAlign.Right, verticalAlign: VerticalAlign.Center);
      void put(int row, int col, CellValue value, CellStyle style) {
        final cell = sheet.cell(CellIndex.indexByColumnRow(columnIndex: col, rowIndex: row));
        cell.value = value;
        cell.cellStyle = style;
      }
      put(0, 0, TextCellValue('PARTNERSHIP LEDGER'), titleStyle);
      for (var col = 1; col < 5; col++) put(0, col, TextCellValue(''), titleStyle);
      put(1, 0, TextCellValue('Partnership'), sectionStyle);
      put(1, 1, TextCellValue(ledger['name'].toString()), normalStyle);
      put(2, 0, TextCellValue('Business'), sectionStyle);
      put(2, 1, TextCellValue(ledger['business_name'].toString()), normalStyle);
      put(4, 0, TextCellValue('Type'), headerStyle);
      put(4, 1, TextCellValue('Date'), headerStyle);
      put(4, 2, TextCellValue('Description / Partner'), headerStyle);
      put(4, 3, TextCellValue('Amount (INR)'), headerStyle);
      put(4, 4, TextCellValue('Paid by / To / Notes'), headerStyle);
      var row = 5;
      for (final e in expenses) {
        put(row, 0, TextCellValue('Expense'), normalStyle);
        put(row, 1, TextCellValue(e['date'].toString()), normalStyle);
        put(row, 2, TextCellValue(e['description'].toString()), normalStyle);
        put(row, 3, DoubleCellValue((e['amount'] as num).toDouble()), amountStyle);
        put(row, 4, TextCellValue('Paid by ${e['paid_by']}'), normalStyle);
        row++;
      }
      for (final e in settlements) {
        put(row, 0, TextCellValue('Settlement'), normalStyle);
        put(row, 1, TextCellValue(e['date'].toString()), normalStyle);
        put(row, 2, TextCellValue('${e['from_partner']} → ${e['to_partner']}'), normalStyle);
        put(row, 3, DoubleCellValue((e['amount'] as num).toDouble()), amountStyle);
        put(row, 4, TextCellValue(e['notes'].toString()), normalStyle);
        row++;
      }
      sheet.setColumnWidth(0, 16);
      sheet.setColumnWidth(1, 16);
      sheet.setColumnWidth(2, 38);
      sheet.setColumnWidth(3, 18);
      sheet.setColumnWidth(4, 38);
      sheet.setRowHeight(0, 30);
      sheet.setRowHeight(4, 26);
      final bytes = book.encode();
      if (bytes == null) throw Exception('Could not create Excel file');
      await FileSaver.instance.saveFile(name: 'Partnership_Ledger_${DateTime.now().millisecondsSinceEpoch}',
        bytes: Uint8List.fromList(bytes), fileExtension: 'xlsx', mimeType: MimeType.microsoftExcel);
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Ledger Excel exported.')));
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Excel export failed: $e')));
    }
  }

  Future<void> _exportLedgerPdf(Map<String, dynamic> ledger, List<Map<String, dynamic>> expenses, List<Map<String, dynamic>> settlements) async {
    PdfDocument? doc;
    try {
      doc = PdfDocument();
      var page = doc.pages.add();
      final font = PdfStandardFont(PdfFontFamily.helvetica, 10);
      final heading = PdfStandardFont(PdfFontFamily.helvetica, 18, style: PdfFontStyle.bold);
      var y = 28.0;
      page.graphics.drawString('Partnership Ledger', heading, bounds: Rect.fromLTWH(24, y, 540, 28));
      y += 34;
      page.graphics.drawString('${ledger['name']} • ${ledger['business_name']}', font, bounds: Rect.fromLTWH(24, y, 540, 20));
      y += 30;
      page.graphics.drawString('SHARED EXPENSES', PdfStandardFont(PdfFontFamily.helvetica, 12, style: PdfFontStyle.bold), bounds: Rect.fromLTWH(24, y, 540, 20));
      y += 22;
      for (final e in expenses) {
        if (y > 760) { page = doc.pages.add(); y = 28; }
        page.graphics.drawString('${e['date']} | ${e['description']} | Paid by ${e['paid_by']} | Rs. ${e['amount']}', font,
          bounds: Rect.fromLTWH(24, y, 540, 22));
        y += 20;
      }
      y += 14;
      page.graphics.drawString('PARTNER SETTLEMENTS', PdfStandardFont(PdfFontFamily.helvetica, 12, style: PdfFontStyle.bold), bounds: Rect.fromLTWH(24, y, 540, 20));
      y += 22;
      for (final e in settlements) {
        if (y > 760) { page = doc.pages.add(); y = 28; }
        page.graphics.drawString('${e['date']} | ${e['from_partner']} to ${e['to_partner']} | Rs. ${e['amount']} | ${e['notes']}', font,
          bounds: Rect.fromLTWH(24, y, 540, 22));
        y += 20;
      }
      final bytes = await doc.save();
      await FileSaver.instance.saveFile(name: 'Partnership_Ledger_${DateTime.now().millisecondsSinceEpoch}',
        bytes: Uint8List.fromList(bytes), fileExtension: 'pdf', mimeType: MimeType.pdf);
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Ledger PDF exported.')));
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('PDF export failed: $e')));
    } finally {
      doc?.dispose();
    }
  }

  Future<void> _togglePartnership(Map<String, dynamic> partnership) async {
    final id = partnership['partnership_id'].toString();
    if (expandedPartnerships.contains(id)) {
      setState(() => expandedPartnerships.remove(id));
      return;
    }
    try {
      final ledger = await api.getPartnershipLedger(id);
      if (!mounted) return;
      setState(() {
        ledgerCache[id] = ledger;
        expandedPartnerships.add(id);
      });
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(e.toString())));
    }
  }

  Future<void> _refreshLedger(Map<String, dynamic> partnership) async {
    final id = partnership['partnership_id'].toString();
    try {
      final ledger = await api.getPartnershipLedger(id);
      if (mounted) setState(() => ledgerCache[id] = ledger);
      await _load();
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(e.toString())));
    }
  }

  Widget _ledgerDetails(Map<String, dynamic> p, Map<String, dynamic> ledger) {
    final members = (ledger['members'] as List? ?? []).map((x) => Map<String, dynamic>.from(x as Map)).toList();
    final expenses = (ledger['expenses'] as List? ?? []).map((x) => Map<String, dynamic>.from(x as Map)).toList();
    final settlements = (ledger['settlements'] as List? ?? []).map((x) => Map<String, dynamic>.from(x as Map)).toList();
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 4, 16, 16),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        const Text('PARTNER BALANCES', style: TextStyle(fontWeight: FontWeight.bold, color: Color(0xFF17233D))),
        ...members.map((m) => ListTile(
          dense: true, contentPadding: EdgeInsets.zero,
          title: Text('${m['partner_name']} • ${m['share_percent']}%'),
          trailing: Text('₹${(m['net_balance'] as num).toStringAsFixed(2)}',
            style: TextStyle(fontWeight: FontWeight.bold, color: (m['net_balance'] as num) >= 0 ? Colors.green : Colors.red)),
        )),
        const Divider(),
        Row(children: [
          const Expanded(child: Text('SHARED EXPENSES', style: TextStyle(fontWeight: FontWeight.bold, color: Color(0xFF17233D)))),
          TextButton.icon(onPressed: () async {
            await _addExpense(p, members);
            await _refreshLedger(p);
          }, icon: const Icon(Icons.add), label: const Text('Add Expense')),
        ]),
        if (expenses.isEmpty) const Text('No shared expenses yet.', style: TextStyle(color: Colors.black54)),
        ...expenses.map((e) => ListTile(
          dense: true, contentPadding: EdgeInsets.zero,
          title: Text(e['description'].toString()),
          subtitle: Text('${e['date']} • Paid by ${e['paid_by']}'),
          leading: const Icon(Icons.receipt_long),
          trailing: Row(mainAxisSize: MainAxisSize.min, children: [
            Text('₹${e['amount']}'),
            PopupMenuButton<String>(onSelected: (v) async {
              if (v == 'edit') await _editExpense(p, e);
              else await _deleteEntry(p['partnership_id'].toString(), e['id'].toString(), true);
              await _refreshLedger(p);
            }, itemBuilder: (_) => const [
              PopupMenuItem(value: 'edit', child: Text('Edit')),
              PopupMenuItem(value: 'delete', child: Text('Delete')),
            ]),
          ]),
        )),
        const Divider(),
        Row(children: [
          const Expanded(child: Text('PARTNER SETTLEMENTS', style: TextStyle(fontWeight: FontWeight.bold, color: Color(0xFF17233D)))),
          TextButton.icon(onPressed: () async {
            await _addSettlement(p, members);
            await _refreshLedger(p);
          }, icon: const Icon(Icons.add), label: const Text('Settlement')),
        ]),
        if (settlements.isEmpty) const Text('No settlements recorded yet.', style: TextStyle(color: Colors.black54)),
        ...settlements.map((e) => ListTile(
          dense: true, contentPadding: EdgeInsets.zero,
          title: Text('${e['from_partner']} → ${e['to_partner']}'),
          subtitle: Text('${e['date']} • ${e['notes']}'),
          leading: const Icon(Icons.swap_horiz),
          trailing: Row(mainAxisSize: MainAxisSize.min, children: [
            Text('₹${e['amount']}'),
            PopupMenuButton<String>(onSelected: (v) async {
              await _deleteEntry(p['partnership_id'].toString(), e['id'].toString(), false);
              await _refreshLedger(p);
            }, itemBuilder: (_) => const [PopupMenuItem(value: 'delete', child: Text('Delete'))]),
          ]),
        )),
        const Divider(),
        Wrap(spacing: 8, children: [
          OutlinedButton.icon(onPressed: () => _exportLedgerExcel(ledger, expenses, settlements),
            icon: const Icon(Icons.table_view), label: const Text('Export Excel')),
          OutlinedButton.icon(onPressed: () => _exportLedgerPdf(ledger, expenses, settlements),
            icon: const Icon(Icons.picture_as_pdf), label: const Text('Export PDF')),
          TextButton.icon(onPressed: () => _refreshLedger(p), icon: const Icon(Icons.refresh), label: const Text('Refresh')),
        ]),
      ]),
    );
  }

  @override
  Widget build(BuildContext context) => ListView(padding: const EdgeInsets.all(22), children: [
    Row(children: [
      const Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('Partnership Ledger', style: TextStyle(fontSize: 22, fontWeight: FontWeight.bold, color: Color(0xFF17233D))),
        Text('Shared expenses, partner contributions and settlement balances', style: TextStyle(fontSize: 12, color: Colors.black54)),
      ])),
      IconButton(onPressed: _load, icon: const Icon(Icons.refresh)),
      if (widget.isAdmin) FilledButton.icon(onPressed: _create, icon: const Icon(Icons.add), label: const Text('New Partnership')),
    ]),
    const SizedBox(height: 14),
    if (loading) const Center(child: Padding(padding: EdgeInsets.all(24), child: CircularProgressIndicator())),
    if (error != null) Card(child: Padding(padding: const EdgeInsets.all(16), child: Text(error!))),
    if (!loading && error == null && items.isEmpty) const Card(child: Padding(padding: EdgeInsets.all(22), child: Text('No partnership ledger linked to this account yet.'))),
    ...items.map((p) {
      final id = p['partnership_id'].toString();
      final members = (p['members'] as List? ?? []).map((x) => Map<String, dynamic>.from(x as Map)).toList();
      final expanded = expandedPartnerships.contains(id);
      final ledger = ledgerCache[id];
      return Card(elevation: 0, margin: const EdgeInsets.only(bottom: 12), clipBehavior: Clip.antiAlias,
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          InkWell(onTap: () => _togglePartnership(p), child: Padding(padding: const EdgeInsets.all(16), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              Expanded(child: Text(p['name'].toString(), style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 16))),
              Icon(expanded ? Icons.expand_less : Icons.expand_more),
            ]),
            Text(p['business_name'].toString(), style: const TextStyle(color: Colors.black54, fontSize: 12)),
            const Divider(),
            ...members.map((m) => Padding(padding: const EdgeInsets.symmetric(vertical: 4), child: Row(children: [
              Expanded(child: Text(m['partner_name'].toString() + ' • ' + m['share_percent'].toString() + '%')),
              Text('₹' + (m['net_balance'] as num).toStringAsFixed(2), style: const TextStyle(fontWeight: FontWeight.bold)),
            ]))),
          ]))),
          if (expanded && ledger != null) _ledgerDetails(p, ledger),
        ]),
      );
    }),
  ]);
}
