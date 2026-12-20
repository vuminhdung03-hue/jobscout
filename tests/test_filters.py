import pytest

from jobscout.filters.citizenship import CitizenshipFilter
from jobscout.filters.profile import LocationFilter, TitleFilter
from jobscout.filters.scam import ScamFilter
from jobscout.settings import Profile
from jobscout.models import Job, Verdict

from conftest import LONG


def job(desc, title="Software Engineer"):
    return Job(source="t", company="C", external_id="1", title=title, url="https://x", description=desc)


@pytest.mark.parametrize("text", [
    "U.S. citizenship is required for this role.",
    "Applicants must be a US citizen.",
    "Must be a United States citizen",
    "US Citizens only.",
    "Requires an active TS/SCI.",
    "Active Secret clearance.",
    "Security clearance required.",
    "This position is subject to ITAR.",
    "Must be a U.S. person as defined by export regulations.",
    "Only US persons may apply.",
    "Applicants must be United States persons.",
])
def test_citizenship_rejects(text):
    assert CitizenshipFilter().evaluate(job(LONG + text)).verdict == Verdict.REJECT


@pytest.mark.parametrize("text", [
    "Must be able to obtain a security clearance.",
    "This role involves export control compliance.",
])
def test_citizenship_unclear_goes_to_review(text):
    assert CitizenshipFilter().evaluate(job(LONG + text)).verdict == Verdict.REVIEW


@pytest.mark.parametrize("text", [
    "",  # not mentioned = eligible
    "We serve customers across the United States.",
    "Must be authorized to work in the US.",
    "We do not sponsor visas at this time.",
    # words ending in "us" followed by "persons" are not "US persons"
    "Thus persons with disabilities are encouraged to apply.",
    "Join us on campus. Persons of all backgrounds are welcome.",
    "We offer a generous bonus. Persons hired in Q1 get extra PTO.",
])
def test_citizenship_passes(text):
    assert CitizenshipFilter().evaluate(job(LONG + text)).verdict == Verdict.PASS


def test_scam_flags_classic_pattern():
    r = ScamFilter().evaluate(job(LONG + "Email jobs@gmail.com via Telegram. Deposit the check for equipment."))
    assert r.verdict == Verdict.REJECT and r.score >= 0.5


def test_scam_clean_posting():
    r = ScamFilter().evaluate(job(LONG))
    assert r.verdict == Verdict.PASS and r.score == 0


@pytest.mark.parametrize("text", [
    # payments / fintech / KYC postings describe these things as the product
    "Build systems for ACH and wire transfer payments.",
    "You'll own our gift card platform and bitcoin custody service.",
    "Build KYC flows that verify SSN, bank account details and routing numbers.",
    "Experience with crypto payment rails is a plus.",
])
def test_scam_ignores_fintech_domain_words(text):
    r = ScamFilter().evaluate(job(LONG + text))
    assert r.verdict == Verdict.PASS and r.score == 0, r.reason


@pytest.mark.parametrize("text", [
    "Please send us your SSN and bank account details to get started.",
    "We need your social security number before the interview.",
    "Provide your routing number for direct deposit setup today.",
    "You will deposit a check and wire the remaining funds to our vendor.",
    "Purchase gift cards for the office and send the codes to your manager.",
    "You will be paid in bitcoin weekly.",
])
def test_scam_flags_asks_aimed_at_applicant(text):
    r = ScamFilter().evaluate(job(LONG + text))
    assert r.verdict == Verdict.REJECT, (text, r)


PROFILE = Profile(title_include=["software engineer", "security"],
                  title_exclude=["senior", "sr.", "lead", "head of", "vp"],
                  locations=["new york", "united states", "usa", "us"])


@pytest.mark.parametrize("title, verdict", [
    ("Software Engineer, Leadership Tools", Verdict.PASS),    # "lead" is a whole word only
    ("Lead Software Engineer", Verdict.REJECT),
    ("Sr. Software Engineer", Verdict.REJECT),
    ("Head of Global Security Assurance", Verdict.REJECT),
    ("VP, Security", Verdict.REJECT),
    ("Software Engineering Intern", Verdict.PASS),             # wanted words match word starts
    ("Cybersecurity Analyst", Verdict.REJECT),                 # ...not the middle of a word
    ("Software Engineer, New Grad", Verdict.PASS),
])
def test_title_matches_whole_words(title, verdict):
    assert TitleFilter(PROFILE).evaluate(job("", title=title)).verdict == verdict


@pytest.mark.parametrize("location, remote, verdict", [
    ("Jerusalem, Israel", False, Verdict.REJECT),              # used to match "usa"
    ("Busan, South Korea", False, Verdict.REJECT),
    ("New York, NY", False, Verdict.PASS),
    ("US, CA, Santa Clara", False, Verdict.PASS),
    ("Remote", True, Verdict.PASS),
    ("Remote - Anywhere", True, Verdict.PASS),
    ("Remote - US", True, Verdict.PASS),
    ("Tokyo, Japan", True, Verdict.REJECT),                    # remote, but somewhere else
    ("Remote (Europe)", True, Verdict.REJECT),
    # US locations written without a country count as the US
    ("San Francisco, California", True, Verdict.PASS),
    ("Austin, TX", False, Verdict.PASS),
    ("Mountain View, CA 94043", False, Verdict.PASS),
    ("Toronto, ON, Canada", False, Verdict.REJECT),
    ("Vancouver, BC, CA, Canada", False, Verdict.REJECT),
    ("Bengaluru, KA, India", False, Verdict.REJECT),
    ("Paris, Île-de-France, France", False, Verdict.REJECT),
    ("", True, Verdict.PASS),
])
def test_location(location, remote, verdict):
    j = job("").model_copy(update={"location": location, "remote": remote})
    assert LocationFilter(PROFILE).evaluate(j).verdict == verdict


def test_us_states_only_count_when_profile_targets_us():
    nyc_only = Profile(locations=["new york"])
    j = job("").model_copy(update={"location": "Austin, TX"})
    assert LocationFilter(nyc_only).evaluate(j).verdict == Verdict.REJECT
