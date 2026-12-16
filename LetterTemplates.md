# Letter templates on Application complete

The Application complete page does not store a template name. It picks an I18n key while rendering `app/views/applications/process/confirmation/index.html.slim`, using `Views::Confirmation::Result` and the helpers in `app/helpers/result_helper.rb`. The letter text is in `config/locales/new_letters_en.yml`, except the older part-payment letter, which is in `config/locales/letters_en.yml`.

The view walks these conditions in order and stops at the first match:

1. A decision override (`decision_override` present) shows next steps only.
2. Evidence marked incorrect (`evidence_check.correct == false` and `incorrect_reason_category` present) uses `new_letters.evidence.evidence_incorrect_html`.
3. A failed benefit check on a refund uses `new_letters.reject.dwp_reject_no_benefits_refund_representation_html` when a representative is present, otherwise `new_letters.reject.dwp_reject_no_benefits_refund_html`. A failed check means `benefits` is true and the last `benefit_check.benefits_valid` is not true.
4. Any other refund uses `new_letters.refund.full_html`, `part_representation_html`, `part_html`, or `not_eligible_html`, from `Views::Confirmation::Result#outcome` (the evidence-check outcome once evidence is no longer outstanding, otherwise `application.outcome`).
5. State `waiting_for_part_payment` uses `new_letters.part-payment.send_part_payment_html` when `show_ucd_changes?` is true, otherwise `letters.part-payment.send_part_payment_html`. UCD is on when `detail.calculation_scheme` is `q4_23`, or when that field is blank and the `band_calculation` feature switch is active.
6. Outcome `full` or `part` with no refund shows next steps only. The part branch tells staff to use the letter on the page, and this template does not render one.
7. Otherwise a failed saving (`saving` present and `passed?` false) uses `new_letters.reject.reject_over_savings_html`.
8. A failed income check uses `new_letters.reject.reject_over_income_no_rep_html` when an evidence check exists and `detail.statement_signed_by` is `applicant`, otherwise `new_letters.reject.reject_over_income_html`. With an evidence check, "failed" means the evidence income is higher than the original income. Without one, it means `income_max_threshold_exceeded` is true.
9. A failed benefit check with no refund uses `new_letters.reject.dwp_reject_no_benefits_representation_html` or `new_letters.reject.dwp_reject_no_benefits_html`.
10. Anything left shows next steps only.

While the application is still `waiting_for_evidence`, the screen with the same heading is `evidence_checks/show.html.slim`. That page always builds `new_letters.new_letters.processed_application`: header, the income sections for `income_kind` (every section when `income_kind` is blank), prisoner income, and footer.

## Which template a reference would show

This prints the key that page would render for a reference. `nil` means that page shows the next-steps text and no letter. The result follows the application as it is now.

```ruby
application = Application.find_by!(reference: "PA26-000002")
confirm = Views::Confirmation::Result.new(application)
helpers = ApplicationController.helpers
prefix = "new_letters.new_letters.processed_application"

key =
  if application.waiting_for_evidence?
    sections = %w[wages child_maintenance benefits_and_credits rental goods_selling]
    parts = ["#{prefix}.header_html"]
    if application.income_kind.blank?
      parts += (sections + %w[bank_statements]).map { |name| "#{prefix}.#{name}_html" }
    else
      parts << "#{prefix}.wages_html" if helpers.display_evidence_section?(application, "wages")
      parts << "#{prefix}.bank_statements_html"
      sections.drop(1).each do |name|
        parts << "#{prefix}.#{name}_html" if helpers.display_evidence_section?(application, name)
      end
    end
    parts + %W[#{prefix}.other_income_header_html #{prefix}.prisoner_income_html #{prefix}.footer_html]
  elsif confirm.decision_overridden?
    nil
  elsif helpers.display_evidence_failed_letter?(application)
    "new_letters.evidence.evidence_incorrect_html"
  elsif helpers.display_benefit_failed_letter?(application) && application.detail.refund?
    confirm.representative.present? ? "new_letters.reject.dwp_reject_no_benefits_refund_representation_html" : "new_letters.reject.dwp_reject_no_benefits_refund_html"
  elsif application.detail.refund?
    if confirm.outcome == "full"
      "new_letters.refund.full_html"
    elsif confirm.outcome == "part" && confirm.representative.present?
      "new_letters.refund.part_representation_html"
    elsif confirm.outcome == "part"
      "new_letters.refund.part_html"
    else
      "new_letters.refund.not_eligible_html"
    end
  elsif application.waiting_for_part_payment?
    helpers.show_ucd_changes?(application.detail.calculation_scheme) ? "new_letters.part-payment.send_part_payment_html" : "letters.part-payment.send_part_payment_html"
  elsif %w[full part].include?(confirm.outcome)
    nil
  elsif helpers.display_savings_failed_letter?(application)
    "new_letters.reject.reject_over_savings_html"
  elsif helpers.display_income_failed_letter?(application)
    helpers.income_failed_letter_key(application)
  elsif helpers.display_benefit_failed_letter?(application)
    confirm.representative.present? ? "new_letters.reject.dwp_reject_no_benefits_representation_html" : "new_letters.reject.dwp_reject_no_benefits_html"
  end

puts key || "(no letter on this page)"
```
