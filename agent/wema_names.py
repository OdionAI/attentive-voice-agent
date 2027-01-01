"""Small hand-curated spelling reference. No customer records or account mapping."""
import re

NAMES = """
Abba Abbas Abdullahi Abdulrahman Abiodun Abiola Abimbola Abosede Abubakar
Ada Adaeze Adaku Adanna Adaora Ade Adebola Adebowale Adebayo Adekunle Adeola
Adeolu Adesewa Adesola Adetola Adetoun Adewale Adeyemi Adamu Adenike Adeniyi
Aderonke Afolabi Afusat Aisha Aishat Akachi Akinsola Akintayo Akintunde
Akinwale Akpan Alabi Alhassan Ali Aminat Amina Aminu Amaka Amarachi Amechi
Anayo Anietie Anu Anuoluwapo Arewa Arinze Asabe Asake Asuquo Atiku Auwal
Ayobami Ayodeji Ayodele Ayomide Ayotunde Azubuike Babatunde Babajide
Babatola Bamidele Bankole Basirat Bello Bimpe Binta Bisola Bolaji Bolanle
Boluwatife Bosede Bukola Bunmi Chiamaka Chibueze Chibuike Chidera
Chidinma Chidiebere Chidi Chigozie Chika Chike Chikelu Chima Chimamanda
Chimezie Chinedu Chinelo Chinonso Chinyere Chioma Chisom Chizoba
Chukwudi Chukwuebuka Chukwuemeka Chukwuma Chukwunonso Damilare Damilola
Danjuma David Dayo Deji Dolapo Ebuka Efe Ekanem Ekene Ekong Ekwueme
Emeka Emmanuel Enitan Eniola Ephraim Esther Etim Eze Ezinne Fadekemi
Fatima Fatimah Femi Folake Folasade Foluso Funke Gbenga Gbolahan Grace
Halima Hadiza Hafsat Hassan Hauwa Ibrahim Idris Ife Ifeanyi Ifeoma
Ifunanya Igwe Ikechukwu Ikenna Iniobong Ireti Itunu Iyabo Jibril
John Joseph Joshua Joy Kalu Kelechi Kehinde Kemi Kikelomo Kunle Lawal
Lekan Lillian Lola Mariam Mary Maryam Michael Moses Musa Mustapha
Nafisa Nkiru Nnamdi Ngozi Nkem Nneka Nnenna Nwabueze Nwankwo Obinna
Odion Ogbonna Okafor Okeke Okonkwo Olamide Olanrewaju Olawale Olayinka
Olayemi Olubunmi Oluwafemi Oluwakemi Oluwaseun Oluwatosin Oluwatoyin
Oluwatobi Olumide Olusegun Olusola Olutayo Omolara Omotola Omotayo
Onyeka Onyinye Opeyemi Osas Osahon Osagie Osaze Paul Peace Peter
Precious Ramat Rahmat Rashidat Sade Samuel Sani Segun Seun Shola
Suleiman Tade Taiwo Tayo Temidayo Temitope Teniola Tobi Tolani
Tolulope Tomiwa Tosin Toyin Uche Uchenna Uchechukwu Udo Udoka Uju
Umar Usman Victor Wale Yakubu Yemi Yetunde Yusuf Zainab Zikora
""".split()


def one_edit(x, y):
    """One insertion, deletion, substitution or adjacent transposition."""
    if min(len(x), len(y)) < 4 or abs(len(x)-len(y)) > 1 or x == y:
        return False
    if len(x) > len(y):
        x, y = y, x
    i = next((i for i, c in enumerate(x) if c != y[i]), len(x))
    if len(x) < len(y):
        return x[i:] == y[i+1:]
    return x[i+1:] == y[i+1:] or (x[i:i+2] == y[i:i+2][::-1] and x[i+2:] == y[i+2:])


def introduction(text):
    match = re.fullmatch(r"(?:my name is|i am called|call me) ([a-z]{4,30})[.!?]*", text.strip(), re.I)
    if not match:
        return None
    raw = match[1].lower()
    if any(raw == n.lower() for n in NAMES):
        return None
    names = {n for n in NAMES if one_edit(raw, n.lower())}
    if len(names) == 1:
        return f"Did you say your name is {names.pop()}?"
