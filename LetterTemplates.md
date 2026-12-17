# Letter templates on Application complete

The Application complete page does not store a template name. It picks an I18n key while rendering `app/views/applications/process/confirmation/index.html.slim`, using `Views::Confirmation::Result` and the helpers in `app/helpers/result_helper.rb`. The letter text is in `config/locales/new_letters_en.yml`, except the older part-payment letter, which is in `config/locales/letters_en.yml`.

A representative version is used only when `Application#represented?` is true: the representative's first and last name together are not blank. `Views::Confirmation::Result` delegates `represented?` to the application. Online applications always save a representative row, and a blank one does not count.

The view walks these conditions in order and stops at the first match:

1. A decision override (`decision_override` present) shows next steps only.
2. Evidence marked incorrect (`evidence_check.correct == false` and `incorrect_reason_category` present) uses `new_letters.evidence.evidence_incorrect_html` when the application is represented, otherwise `new_letters.evidence.evidence_incorrect_non_rep_html`.
3. A failed benefit check on a refund uses `new_letters.reject.dwp_reject_no_benefits_refund_representation_html` when the application is represented, otherwise `new_letters.reject.dwp_reject_no_benefits_refund_html`. A failed check is `display_benefit_failed_letter?`: `benefits` is true, accepted paper evidence (`benefit_override.correct`) is not, and either there is no DWP check and `benefit_override.correct` is false, or the last `benefit_check.benefits_valid` is not true.
4. Any other refund uses the evidence-check outcome once evidence is no longer outstanding, otherwise `application.outcome` (`Views::Confirmation::Result#outcome`). `full` uses `new_letters.refund.full_representative_html` or `full_html`. `part` uses `part_representation_html` or `part_html`. Anything else uses `not_eligible_html` or `not_eligible_non_rep_html`. The first key of each pair is the represented one.
5. State `waiting_for_part_payment` uses `new_letters.part-payment.send_part_payment_html` or `send_part_payment_non_rep_html` when `show_ucd_changes?` is true, otherwise `letters.part-payment.send_part_payment_html`. UCD is on when `detail.calculation_scheme` is `q4_23`, or when that field is blank and the `band_calculation` feature switch is active. The older letter has no applicant version.
6. Outcome `full` or `part` with no refund shows next steps only. The part branch tells staff to use the letter on the page, and this template does not render one.
7. Otherwise a failed saving (`saving` present and `passed?` false) uses `new_letters.reject.reject_over_savings_html` when the application is represented, otherwise `new_letters.reject.reject_over_savings_non_rep_html`.
8. A failed income check uses `new_letters.reject.reject_over_income_html` when the application is represented, otherwise `new_letters.reject.reject_over_income_no_rep_html` (`income_failed_letter_key`). With an evidence check, failed means the evidence income is positive and higher than the original income, and a blank or zero original income counts as 0. Without one, it means `income_max_threshold_exceeded` is true. A nil value does not count.
9. A failed benefit check with no refund uses `new_letters.reject.dwp_reject_no_benefits_representation_html` or `new_letters.reject.dwp_reject_no_benefits_html`.
10. Anything left shows next steps only.

While the application is still `waiting_for_evidence`, the screen with the same heading is `evidence_checks/show.html.slim`. That page always builds `new_letters.new_letters.processed_application`: header, the income sections for `income_kind` (every section when `income_kind` is blank), prisoner income, and footer.

## What is stored

What is stored are the application facts that choice reads:

- `applications.outcome`, `state`, `benefits`, `income`, `income_max_threshold_exceeded`, and `income_kind`
- `details.refund`, `calculation_scheme`, and `fee`
- `savings.passed`
- the latest `benefit_checks.benefits_valid`
- `benefit_overrides.correct`
- `evidence_checks.correct`, `incorrect_reason_category`, `outcome`, and `income`
- whether a `decision_overrides` row exists
- the representative's first and last name, and the applicant name used to fill the letter

`applications` is the only model with a change history, so a later edit to those application columns can be seen in `versions`. The related rows above are stored as they are now, with no copy of the letter they produced.

## Which template a reference would show

Define this in a Rails console, then call `letter_template("PA26-000002")`. It returns the I18n key that page would render, or an array of keys for the evidence-request letter. `nil` means that page shows the next-steps text and no letter. The result follows the application as it is now. `ActiveRecord::Base.logger.silence` hides the SQL log, so the console prints the key.

```ruby
def letter_template(reference)
  ActiveRecord::Base.logger.silence do
    application = Application.find_by!(reference: reference)
    confirm = Views::Confirmation::Result.new(application)
    helpers = ApplicationController.helpers
    prefix = "new_letters.new_letters.processed_application"

    if application.waiting_for_evidence?
      sections = %w[wages bank_statements child_maintenance benefits_and_credits rental goods_selling]
      parts = ["#{prefix}.header_html"]
      if application.income_kind.blank?
        parts += sections.map { |name| "#{prefix}.#{name}_html" }
      else
        parts << "#{prefix}.wages_html" if helpers.display_evidence_section?(application, "wages")
        parts << "#{prefix}.bank_statements_html"
        %w[child_maintenance benefits_and_credits rental goods_selling].each do |name|
          parts << "#{prefix}.#{name}_html" if helpers.display_evidence_section?(application, name)
        end
      end
      return parts + %W[#{prefix}.other_income_header_html #{prefix}.prisoner_income_html #{prefix}.footer_html]
    end

    return nil if confirm.decision_overridden?

    if helpers.display_evidence_failed_letter?(application)
      return confirm.represented? ? "new_letters.evidence.evidence_incorrect_html" : "new_letters.evidence.evidence_incorrect_non_rep_html"
    end

    if helpers.display_benefit_failed_letter?(application) && application.detail.refund?
      return confirm.represented? ? "new_letters.reject.dwp_reject_no_benefits_refund_representation_html" : "new_letters.reject.dwp_reject_no_benefits_refund_html"
    end

    if application.detail.refund?
      if confirm.outcome == "full"
        return confirm.represented? ? "new_letters.refund.full_representative_html" : "new_letters.refund.full_html"
      end
      return "new_letters.refund.part_representation_html" if confirm.outcome == "part" && confirm.represented?
      return "new_letters.refund.part_html" if confirm.outcome == "part"

      return confirm.represented? ? "new_letters.refund.not_eligible_html" : "new_letters.refund.not_eligible_non_rep_html"
    end

    if application.waiting_for_part_payment?
      if helpers.show_ucd_changes?(application.detail.calculation_scheme)
        return confirm.represented? ? "new_letters.part-payment.send_part_payment_html" : "new_letters.part-payment.send_part_payment_non_rep_html"
      end

      return "letters.part-payment.send_part_payment_html"
    end

    return nil if %w[full part].include?(confirm.outcome)

    if helpers.display_savings_failed_letter?(application)
      return confirm.represented? ? "new_letters.reject.reject_over_savings_html" : "new_letters.reject.reject_over_savings_non_rep_html"
    end

    return helpers.income_failed_letter_key(application) if helpers.display_income_failed_letter?(application)

    if helpers.display_benefit_failed_letter?(application)
      return confirm.represented? ? "new_letters.reject.dwp_reject_no_benefits_representation_html" : "new_letters.reject.dwp_reject_no_benefits_html"
    end

    nil
  end
end
```
