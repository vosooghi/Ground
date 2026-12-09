using Ground.Extensions.DependencyInjection;

var builder = WebApplication.CreateBuilder(args);

builder.Services.AddControllers();
builder.Services.AddEndpointsApiExplorer();
builder.Services.AddSwaggerGen();

IConfiguration configuration = builder.Configuration;

/// <summary>
/// Add Trani Translator to the service collection.
/// It will read the configuration from the appsettings.json file and add the TraniTranslator service to the service collection.
/// The configuration section name is "TraniTranslator".
/// You can also use the overload that takes an action to configure the options.
/// </summary>
builder.Services.AddGroundTraniTranslator(configuration, "TraniTranslator");

var app = builder.Build();

// Configure the HTTP request pipeline.
if (app.Environment.IsDevelopment())
{
    app.UseSwagger();
    app.UseSwaggerUI();
}

app.UseHttpsRedirection();

app.UseAuthorization();

app.MapControllers();

app.Run();
