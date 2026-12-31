import datetime

from tests import factories
from tests.common import ApiBaseTest
from webservices.api_setup import api
from webservices.common.models import ScheduleD
from webservices.schemas import ScheduleDSchema
from webservices.resources.sched_d import ScheduleDView, ScheduleDViewBySubId


class TestScheduleDView(ApiBaseTest):
    def test_fields(self):
        [
            factories.ScheduleDViewFactory(),
        ]
        results = self._results(api.url_for(ScheduleDView))
        assert len(results) == 1
        assert results[0].keys() == ScheduleDSchema().fields.keys()

    def test_filters(self):
        filters = [
            ('image_number', ScheduleD.image_number, ['123', '456']),
            ('committee_id', ScheduleD.committee_id, ['C00000001', 'C00000002']),
            ('report_year', ScheduleD.report_year, [2023, 2019]),
            ('report_type', ScheduleD.report_type, ['60D', 'Q3']),
            ('filing_form', ScheduleD.filing_form, ['F3P', 'F3X']),
            ('committee_type', ScheduleD.committee_type, ['P', 'H'])
        ]
        for label, column, values in filters:
            [factories.ScheduleDViewFactory(**{column.key: value}) for value in values]
            results = self._results(api.url_for(ScheduleDView, **{label: values[0]}))
            assert len(results) == 1
            assert results[0][column.key] == values[0]

    def test_filter_fulltext_field(self):
        names = ['OFFICE MAX', 'MAX AND ERMAS', 'OFFICE MAX CONSUMER CREDIT CARD']
        [factories.ScheduleDViewFactory(creditor_debtor_name=name) for name in names]
        results = self._results(
            api.url_for(ScheduleDView, creditor_debtor_name='OFFICE')
        )
        self.assertEqual(len(results), 2)
        self.assertEqual(results[1]['creditor_debtor_name'], 'OFFICE MAX')

    def test_filter_match_field(self):
        names = ['DUES', 'PRINTING', 'ENTERTAINMENT']
        [factories.ScheduleDViewFactory(nature_of_debt=name) for name in names]
        results = self._results(
            api.url_for(ScheduleDView, nature_of_debt='ENTERTAINMENT')
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['nature_of_debt'], 'ENTERTAINMENT')

    def test_filter_range(self):
        [
            factories.ScheduleDViewFactory(
                amount_incurred_period=1,
                outstanding_balance_beginning_of_period=1,
                outstanding_balance_close_of_period=1,
                coverage_start_date=datetime.date(2011, 1, 1),
                coverage_end_date=datetime.date(2011, 8, 27)
            ),
            factories.ScheduleDViewFactory(
                amount_incurred_period=2,
                outstanding_balance_beginning_of_period=2,
                outstanding_balance_close_of_period=2,
                coverage_start_date=datetime.date(2012, 1, 1),
                coverage_end_date=datetime.date(2012, 2, 27)
            ),
            factories.ScheduleDViewFactory(
                amount_incurred_period=3,
                outstanding_balance_beginning_of_period=3,
                outstanding_balance_close_of_period=3,
                coverage_start_date=datetime.date(2013, 1, 1),
                coverage_end_date=datetime.date(2013, 5, 5)
            ),
            factories.ScheduleDViewFactory(
                amount_incurred_period=4,
                outstanding_balance_beginning_of_period=3,
                outstanding_balance_close_of_period=4,
                coverage_start_date=datetime.date(2014, 1, 1),
                coverage_end_date=datetime.date(2014, 6, 6)
            ),
        ]
        # load_date min, max
        min_date = datetime.date(2013, 1, 1)

        results = self._results(api.url_for(ScheduleDView, min_coverage_start_date=min_date))
        self.assertTrue(
            all(
                each['coverage_start_date'] >= min_date.isoformat()
                for each in results
            )
        )
        results = self._results(api.url_for(ScheduleDView, min_coverage_end_date=min_date))
        self.assertTrue(
            all(
                each['coverage_end_date'] >= min_date.isoformat()
                for each in results
            )
        )
        max_date = datetime.date(2014, 1, 1)

        results = self._results(api.url_for(ScheduleDView, max_coverage_start_date=min_date))
        self.assertTrue(
            all(
                each['coverage_start_date'] <= max_date.isoformat()
                for each in results
            )
        )
        results = self._results(api.url_for(ScheduleDView, max_coverage_end_date=min_date))
        self.assertTrue(
            all(
                each['coverage_end_date'] <= max_date.isoformat()
                for each in results
            )
        )

        results = self._results(
            api.url_for(ScheduleDView, min_coverage_end_date=min_date, max_coverage_end_date=max_date)
        )
        self.assertTrue(
            all(
                min_date.isoformat() <= each['coverage_end_date'] <= max_date.isoformat()
                for each in results
            )
        )
        results = self._results(
            api.url_for(ScheduleDView, min_coverage_start_date=min_date, max_coverage_start_date=max_date)
        )

        self.assertTrue(
            all(
                min_date.isoformat() <= each['coverage_start_date'] <= max_date.isoformat()
                for each in results
            )
        )
        min_amount = 2
        max_amount = 3
        filters = [
            (
                "amount_incurred_period",
                "min_amount_incurred",
                "max_amount_incurred"
            ),
            (
                "outstanding_balance_beginning_of_period",
                "min_amount_outstanding_beginning",
                "max_amount_outstanding_beginning"),
            (
                "outstanding_balance_close_of_period",
                "min_amount_outstanding_close",
                "max_amount_outstanding_close"
            ),
        ]
        for output_field, min_filter, max_filter in filters:
            results = self._results(api.url_for(ScheduleDView, **{min_filter: min_amount}))
            self.assertTrue(
                all(each[output_field] >= min_amount for each in results)
            )
            results = self._results(api.url_for(ScheduleDView, **{max_filter: max_amount}))
            self.assertTrue(
                all(each[output_field] <= max_amount for each in results)
            )
            results = self._results(
                api.url_for(ScheduleDView, **{min_filter: min_amount, max_filter: max_amount})
            )
            self.assertTrue(
                all(
                    min_amount <= each[output_field] <= max_amount
                    for each in results
                )
            )

    def test_sort_ascending(self):
        [
            factories.ScheduleDViewFactory(sub_id=1, coverage_end_date='2017-01-02'),
            factories.ScheduleDViewFactory(sub_id=2, coverage_end_date='2017-01-01'),
        ]
        results = self._results(api.url_for(ScheduleDView, sort=['coverage_end_date']))
        self.assertEqual(results[0]['coverage_end_date'], '2017-01-01')
        self.assertEqual(results[1]['coverage_end_date'], '2017-01-02')

    def test_sort_descending(self):
        [
            factories.ScheduleDViewFactory(sub_id=1),
            factories.ScheduleDViewFactory(sub_id=2),
        ]
        results = self._results(api.url_for(ScheduleDView, sort=['-sub_id']))
        self.assertEqual(results[0]['sub_id'], '2')
        self.assertEqual(results[1]['sub_id'], '1')

    def test_multi_sort_coverage_end_date_and_sub_id(self):
        # Sort first by coverage_end_date, then by sub_id
        # For rows with the same coverage_end_date, sort sub_id in descending order.
        [
            factories.ScheduleDViewFactory(sub_id=1, coverage_end_date='2017-01-01'),
            factories.ScheduleDViewFactory(sub_id=2, coverage_end_date='2017-01-01'),
        ]
        results = self._results(api.url_for(ScheduleDView, sort=['-coverage_end_date', '-sub_id']))
        self.assertEqual(results[0]['sub_id'], '2')
        self.assertEqual(results[1]['sub_id'], '1')

    def test_schedule_d_filter_form_line_number(self):
        [
            factories.ScheduleDViewFactory(line_number='9', filing_form='F3X'),
            factories.ScheduleDViewFactory(line_number='10', filing_form='F3X'),
            factories.ScheduleDViewFactory(line_number='12', filing_form='F3'),
            factories.ScheduleDViewFactory(line_number='9', filing_form='F3'),
        ]
        results = self._results(
            api.url_for(ScheduleDView, form_line_number='f3X-9')
        )
        self.assertEqual(len(results), 1)

        results = self._results(
            api.url_for(ScheduleDView, form_line_number=('f3x-9', 'f3X-10'))
        )
        self.assertEqual(len(results), 2)

        # test NOT a form_line_number
        results = self._results(
            api.url_for(ScheduleDView, form_line_number='-F3x-10')
        )
        self.assertEqual(len(results), 3)

        # invalid form_line_number testing for sched_d
        response = self.app.get(
            api.url_for(ScheduleDView, form_line_number='f3x10')
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn(b'Invalid form_line_number', response.data)


class TestScheduleDViewBySubId(ApiBaseTest):
    def test_sub_id_field(self):
        [
            factories.ScheduleDViewBySubIdFactory(sub_id='101'),
            factories.ScheduleDViewBySubIdFactory(sub_id='102'),
        ]
        results = self._results(api.url_for(ScheduleDViewBySubId, sub_id='101'))
        assert len(results) == 1
        assert results[0].keys() == ScheduleDSchema().fields.keys()
