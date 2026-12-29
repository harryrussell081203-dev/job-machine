"""First names, for greeting somebody whose address is one word.

jane@ is Jane. hireme@, myfuture@ and poole@ are an inbox, a slogan and a
branch office, and each of them was once greeted as if it were a person.
Nothing about the shape of the word tells them apart, so this is a list.

A name that is missing costs nothing: the letter opens "Hi," instead. So
names that are also a town with a branch in it (Chester, Preston, Lincoln,
Beverley) or an everyday word (Hope, Mason) are left out on purpose.
"""

FIRST_NAMES = frozenset("""
aaron abbie abby abdul abdullah abel abid abigail adam adebayo adele adeola
adnan adrian adriana adrianna adrienne agata agnes agnieszka ahmed aidan aiden
aileen ailsa aimee aine aisha aisling ajay akash alan alana alasdair alastair
albert alberto alec aled alejandro aleksandra alena alessandra alessandro alex
alexa alexander alexandra alexandru alexia alexis alf alfie alfred alfredo
alice alicia alina alisha alison alistair alister alka allan allen allison
alma alun alvin alyson alyssa amanda amandeep amar amara amber amelia amie
amina amir amira amit amy ana anand anastasia andre andrea andreas andreea
andrei andrew andrius andrzej andy angela angelica angelina angelo angie angus
anika anil anisha anita anja anjali ankit ann anna annabel annabelle anne
anneka annette annie annika annmarie anthea anthony antoinette anton antonia
antonio anya aoife april archie arjun arlene arnold arron arthur artur arturo
arun asad asha ashish ashleigh ashley ashok asif asma astrid atif audrey ava
axel ayesha ayo aysha azeem babatunde barbara barnaby barry bart bartosz basil
baz beata beatrice becca becci becky belinda bella ben benedict benjamin benji
bernadette bernard bernice bernie bert beryl bess beth bethan bethany betsy
betty bev beverly bharat bhavesh bianca bilal bill billie billy blessing bob
bobbie bobby bogdan bonnie boris brad bradley brandon breda brenda brendan
brett brian bridget bridie briony brittany bronagh bronwen bruce bruno bryan
bryn bryony byron cailin caitlin callum calum calvin cameron camilla camille
candice cara carina carl carla carlo carlos carly carmel carmen carol carole
caroline carolyn carrie carys casey cassandra cassie cat catalin cathal
catherine cathy catriona cecilia cedric celeste celia celine ceri chad chantal
chantelle charis charlene charles charley charlie charlotte charmaine chas
cheri cheryl chidi chinedu chioma chloe chris chrissie christa christian
christina christine christopher christy ciara ciaran cillian cindy claire
clara clare clarence clark claude claudia claudio cliff clifford clinton clive
clodagh cody colette colin colleen colm conall connie connor conor conrad
constance cora corey corinne cormac costel courtney craig cristian cristina
crystal curtis cynthia cyril dafydd daisy dale damian damien damon dan dana
daniel daniela daniella danielle danny daphne darcy daren darius darragh
darrel darrell darren darryl daryl dave david davina dawid dawn dean deanna
deb debbie debora deborah debra debs declan dee deepa deepak deepika deirdre
delia delores delyth demi denis denise dennis denzil derek dermot derrick des
desiree desmond dessie dewi dexter dez diana diane dianna dianne diarmuid
diego dilen dilip dimitri dina dinesh dionne dipesh dirk divya dmitri dmitry
dolores dominic dominik dominika dominique don donal donald donna donovan dora
doreen doris dorota dorothy doug dougal dougie douglas duncan dustin dwayne
dylan eamon eamonn ebony eddie eddy edgar edith edmund edna eduardo edward
edwin edyta efe eileen eilidh eilis eimear elaine eleanor elena eleni eleri
eli elias elijah elisa elisabeth elise elisha eliza elizabeth ella elle ellen
ellie elliot elliott ellis elodie eloise elsa elsie elspeth elton emeka emer
emil emilia emilie emily emlyn emma emmanuel emmett enrico enrique enzo eoghan
eoin eric erica erik erika erin ernest ernie esme estelle esther ethan ethel
euan eugene eugenie eunice eva evan eve evelyn evie ewa ewan ewelina ezra
fabian fabio fabrizio faisal farah farhan farida faruk fatima fay faye
felicity felix femi fergal fergus fernando filip finlay finley finn fintan
fiona fionn fionnuala flavia flora florence florian floyd folake fran frances
francesca francesco francine francis francois frank frankie franklin fraser
fred freda freddie freddy frederick freya fritz funmi gabby gabriel gabriela
gabriella gabrielle gagan gail gareth garry garth gary gavin gavyn gayle
gaynor gaz gemma genevieve geoff geoffrey george georgia georgie georgina
geraint gerald geraldine gerard gerry gethin ghulam gianni gilbert giles gill
gillian gina ginny giorgio giovanni gita giuseppe gladys glen glenda glenn
glenys gloria glyn glynis gordon gosia grace graeme graham grahame grainne
grant grazyna greg gregor gregory greta gretchen griff grzegorz guillaume
gunther gurdeep gurpreet guy gwen gwendolyn gwilym gwyn gwyneth hamid hamish
hamza hana hank hannah hans hardeep harish harold harpreet harriet harry harsh
harvey haseeb hassan hattie hayden hayley hazel heather hector heidi helen
helena helene helga henk henrietta henrik henry herbert hilary hilda himanshu
holly horace howard hubert hugh hugo humphrey hussain hussein huw iain ian
ibrahim idris ieva ifeoma igor ikenna ikram ilona imelda imogen imran ines
ingrid ioan ioana iona ionut irena irene irfan irina iris irma isaac isabel
isabella isabelle isla ismail isobel istvan ivan ivana ivor ivy iwan iwona
izabela izzy jacek jack jackie jacob jacqueline jacquelyn jacques jacqui jade
jag jagdeep jago jaime jake jakub jamal james jamie jan jana jane janek janet
janette janice janie janine jared jarek jaroslaw jarrod jas jasmin jasmine
jason jasper jaspreet jaswinder jatin javed javier jay jayden jayesh jayne jaz
jean jeanette jeannette jeannie jeannine jed jeff jeffrey jem jemima jemma jen
jenna jenni jennie jennifer jenny jens jeremiah jeremy jermaine jerome jerry
jess jesse jessica jessie jethro jez jill jillian jim jimmy jitendra joachim
joan joana joann joanna joanne joao joaquin jocelyn jodi jodie jody joe joel
joelle joey johan johanna johannes john johnathan johnny jolanta jolene jon
jonah jonas jonathan jonny jordan jorge jose josef josefina joselyn joseph
josephine josh joshua josie joy joyce juan juanita jude judith judy jules
julia julian juliana julianne julie julien juliet juliette julio julius june
jurgen justin justina justine justyna kaitlin kaitlyn kamal kamil kamila
kamran kane kara karan karen karim karin karina karl karla karol karolina
karthik kasia kasper kat katarzyna kate katerina kath katharine katherine
kathleen kathryn kathy katia katie katrina katy katya kavita kay kaye kayla
kayleigh kaz keeley keely keir keira keiran keith kelli kellie kelly kelsey
kelvin kemi ken kendra kenneth kenny keri kerri kerrie kerry kev kevin khadija
khalid kiera kieran kieron kiersten kim kimberley kimberly kinga kingsley
kiran kirk kirsten kirstie kirstin kirsty kishan kitty klara klaudia klaus
kofi kojo konrad kris krish krishna krista kristen kristian kristin kristina
kristine krystian krystyna krzysztof kuba kuldeep kunal kurt kwame kwesi kyle
lachlan laila lana lance lara larissa larry lars lashawn laszlo laura lauren
laurence laurie lavinia lawrence leah leanne lee leila len lena lennie lenny
leo leon leona leonard leonie leroy les lesley leslie lester leticia lewis
lexi liam liane lianne libby lidia lila lilian lillian lily lina linda lindsay
lindsey linus lionel lisa liv livia liz liza lizzie lloyd logan lois lola lora
lorcan lorena lorenzo loretta lorna lorraine lottie lou louie louis louisa
louise loz luca lucas lucia lucian lucie lucille lucinda lucy luis luisa lukas
lukasz luke luther lydia lyle lyn lynda lyndon lyndsay lyndsey lynette lynn
lynne lynsey lynton mabel maciej macy maddie maddy madeleine madeline madhu
madison maeve magda magdalena maggie magnus mags mahmood mahmoud mairead mairi
maisie maja malachy malcolm malgorzata mandeep mandy manish manisha manjit
manoj manuel mara marc marcel marcela marcella marcia marcin marco marcus
marek margaret margarita margie margo margot maria mariam marian mariana
marianne marie marija marilyn marina mario marion marisa marius mariusz
marjorie mark marko markus marlene marlon marta martha martin martina martyn
martyna marvin mary maryam mateusz mathew mathias matilda matt matteo matthew
matthias matthieu maud maura maureen maurice mavis max maxim maxine maxwell
maya mayur meena meera meg megan meghan mehmet mehreen mel melanie melinda
melissa melody melvin melvyn meredith mervyn mhairi mia michael michaela
michal michele michelle mick mickey miguel mihaela mihai mike mikey mikhail
mila mildred milena miles millicent millie milo mimi mina miranda mircea
miriam miroslaw misha mitch mitchell mitesh mohamed mohammad mohammed mohan
mohit moira mollie molly mona monica monika monique morag morris morven moses
moshe moya muhammad mukesh murali murdo muriel murray mustafa myfanwy myles
myra myrna nadeem nadia nadine naeem naima nancy naomi narinder nasir nasreen
nat natalia natalie natasha nate nath nathan nathaniel navdeep naveed naveen
nazia neal neelam neha neil nell nellie nia niall niamh nic nichola nicholas
nick nicki nickie nicky nicola nicolae nicolas nicole nicolette nige nigel
nihal nikesh nikhil nikita nikki nikolai nikos nilesh nina niraj nisha nitin
noah noel noelle nora noreen norma norman nuala nuno octavia oisin ola olaf
oleg olga oli olive oliver olivia olivier ollie olu olumide oluwaseun olwen
omar ondrej oonagh orla orlando osama oscar osman oswald otis otto owain owen
pablo paddy padraig paige pam pamela pankaj paolo parminder pascal pat patrice
patricia patricio patrick patrycja patryk patsy patti paul paula paulette
paulina pauline paulo pavel pawel pearl pedro peggy penelope penny percy perry
pete peter petr petra phil philip philippa philippe phillip phillipa phoebe
phyllis pierre piers piotr pip pippa polly pooja poonam poppy prakash pranav
pras prashant pratik praveen preeti prem priscilla priti priya priyanka
przemek przemyslaw quentin quinn rab rabia rachael racheal rachel rachelle
radha radoslaw radu rafael rafal rafi raheem rahim rahul raj rajan rajat
rajesh rajinder rajiv rakesh ralf ralph raman ramesh ramon ramona ranjit raoul
raphael raquel rashid rashmi raul ravi ravinder ray raymond razvan rebecca
rebekah reece reena reg reggie regina reginald rehan rehana reinhard remi rena
renata renato rene renee renu reuben rex rhian rhiann rhianna rhiannon rhoda
rhodri rhona rhonda rhys ria ricardo rich richard richie rick ricki ricky
rikki riley rishi rita ritchie rizwan rob robbie robert roberta roberto robin
robyn rochelle rod roddy roderick rodney rodrigo roger rohan rohit roisin
roland rolf roma roman romana romy ron rona ronald ronan ronnie rory rosa
rosalie rosalind rosalyn rosanna rose roseanne rosemarie rosemary rosie roslyn
ross rowan rowena roxanne roy ruairi ruaridh ruben ruby rudi rudolf rudy rufus
rukhsana rupa rupert russ russell ruth ryan ryszard sabina sabine sabrina
sacha sachin sadia sadie sadiq sahil saif saima sajid sal saleem salim sally
salma salman sam samantha sameer samina samir sammy samuel sana sandeep sandi
sandie sandra sandro sandy sangeeta sanjay sanjeev santiago saoirse sara sarah
sarita sasha saskia satish satnam saul scarlett scott seamus sean seb
sebastian seema segun selena selina selwyn serena serge sergei sergio sergiu
seth shabana shabir shafiq shahid shakil shamim shan shane shania shannon
sharon shaun shauna shawn shay shaz sheena sheikh sheila sheldon shelley
shelly sheree sheridan sherri sherrie sherry sheryl shilpa shirley shiv
shivani shona shreya shweta sian sid sidney sienna sigrid silas silvia simeon
simon simona simone simran sinead siobhan siva slawomir sofia sohail solomon
sonia sonja sonny sonya sophia sophie soraya soren stacey stacie stacy stan
stefan stefania stefano stella steph stephan stephane stephanie stephen steve
steven stew stewart stu stuart sudhir sue sufyan sujata suleiman suman sunil
sunita suraj suresh surinder susan susanna susannah susanne susie suzanne
suzie suzy sven svetlana swati sybil syed sylvester sylvia sylvie sylwia
szymon tabitha tadeusz tahir tahira taiwo tamara tami tammie tammy tamsin
tania tanya tara tariq tarun tash tasha tatiana ted teddy tejal temitope
terence teresa teri terrance terrence terri terry tess tessa thelma theo
theodora theodore theresa therese thierry thomas tia tiago tiffany tilly tim
timothy tina tobi tobias toby todd tom tomas tomasz tommy toni tonia tony
tonya tracey traci tracie tracy travis trev trevor tricia trina trish trisha
tristan tristram troy trudi trudy tudor tunde tyler tyrone tyson uche uday
umar umesh una ursula usha usman uzma val valentina valentine valerie vanessa
varun vasile vasily vaughan vaughn velma venkat vera verity vernon veronica
veronika vic vicki vickie vicky victor victoria vijay vik vikas viki vikki
vikram viktor viktoria vinay vince vincent vincenzo vineet vinod viola violet
viorel vipul virginia vishal viv vivek vivian vivien vivienne vlad vladimir
volker waheed waldemar wallace wally walter wanda waqar waqas warren waseem
wayne wendy wenona weronika wes wesley whitney wiktor wilf wilfred will willem
william willie willy wilma winifred winnie winston wojciech wojtek wolfgang
xavier yannick yash yasin yasir yasmin yasmine yaw yemi yetunde yolanda yousaf
youssef yuki yusuf yvette yvonne zac zach zachary zack zaheer zahid zahra zain
zainab zak zane zara zaynab zbigniew zeeshan zena zia zoe zoey zofia zubair
zuzanna
""".split())
